#!/usr/bin/env python3
"""orphan-sweeper — 방치된 에이전트/개발 서버 잔해를 찾아 종료한다.

핵심 원칙: "고아인 것 같다"로 죽이지 않는다. 아래 5개를 모두 통과한 것만 죽인다.

  1) 고아 판정   — 부모가 죽어 systemd(사용자 매니저)로 재부모화된 프로세스
  2) 분류 판정   — config.toml [targets] 패턴에 걸리는 에이전트/MCP/개발서버
  3) 실측 유휴   — CPU 틱을 두 번 재서 그 사이 증가가 0
  4) 누적 비율   — 경과 대비 누적 CPU가 임계 미만 (장기 실행이어도 일하면 제외)
  5) 보호 목록   — systemd 유닛 관리 프로세스, 앱, 내 세션 조상/자손은 제외

사용법:
  ./sweeper.py --dry-run          # 무엇을 죽일지 출력만
  ./sweeper.py                    # 실제 종료
  ./sweeper.py --report           # report 모드 강제
  ./sweeper.py --json             # 기계 판독용 출력
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path

CLK_TCK = os.sysconf("SC_CLK_TCK")
PROC = Path("/proc")
DEFAULT_CONFIG = Path(__file__).resolve().parent / "config.toml"


# ── 저수준 /proc 읽기 ──────────────────────────────────────────────
def boot_time() -> float:
    for line in (PROC / "stat").read_text().splitlines():
        if line.startswith("btime "):
            return float(line.split()[1])
    return 0.0


def read_stat(pid: int) -> dict | None:
    """/proc/<pid>/stat 파싱. comm에 공백/괄호가 있어도 안전하게 처리."""
    try:
        raw = (PROC / str(pid) / "stat").read_text()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None
    rp = raw.rfind(")")
    if rp < 0:
        return None
    parts = raw[rp + 2 :].split()
    if len(parts) < 20:
        return None
    try:
        return {
            "state": parts[0],
            "ppid": int(parts[1]),
            "tty_nr": int(parts[4]),
            "utime": int(parts[11]),
            "stime": int(parts[12]),
            "starttime": int(parts[19]),
        }
    except (ValueError, IndexError):
        return None


def read_cmdline(pid: int) -> str:
    try:
        raw = (PROC / str(pid) / "cmdline").read_bytes()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return ""
    return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()


def read_comm(pid: int) -> str:
    try:
        return (PROC / str(pid) / "comm").read_text().strip()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return "?"


def read_rss_kb(pid: int) -> int:
    try:
        for line in (PROC / str(pid) / "status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        pass
    return 0


def read_uid(pid: int) -> int | None:
    try:
        text = (PROC / str(pid) / "status").read_text()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None
    for line in text.splitlines():
        if line.startswith("Uid:"):
            try:
                return int(line.split()[1])
            except (ValueError, IndexError):
                return None
    return None


def read_cgroup(pid: int) -> str:
    try:
        return (PROC / str(pid) / "cgroup").read_text()
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return ""


def all_pids() -> list[int]:
    return [int(p.name) for p in PROC.iterdir() if p.name.isdigit()]


def established_inodes() -> set[str]:
    """지금 연결이 살아있는 소켓 inode 집합 (state 01 = ESTABLISHED)."""
    inodes: set[str] = set()
    for name in ("tcp", "tcp6"):
        try:
            lines = (PROC / "net" / name).read_text().splitlines()[1:]
        except (FileNotFoundError, PermissionError):
            continue
        for ln in lines:
            f = ln.split()
            if len(f) > 9 and f[3] == "01":
                inodes.add(f[9])
    return inodes


def holds_established(pid: int, busy: set[str]) -> bool:
    """이 프로세스가 누군가와 연결된 소켓을 잡고 있으면 True."""
    fd_dir = PROC / str(pid) / "fd"
    try:
        for fd in fd_dir.iterdir():
            try:
                target = os.readlink(fd)
            except (FileNotFoundError, PermissionError, OSError):
                continue
            if target.startswith("socket:["):
                inode = target[8:-1]
                if inode in busy:
                    return True
    except (FileNotFoundError, PermissionError):
        return False
    return False


def snapshot() -> dict[int, dict]:
    """전체 프로세스의 현재 상태를 한 번에 읽는다."""
    now = time.time()
    btime = boot_time()
    snap: dict[int, dict] = {}
    for pid in all_pids():
        st = read_stat(pid)
        if st is None or st["state"] == "Z":
            continue
        if st["ppid"] == 0:
            continue  # 커널 스레드
        snap[pid] = {
            **st,
            "pid": pid,
            "comm": read_comm(pid),
            "cmdline": read_cmdline(pid),
            "rss_kb": read_rss_kb(pid),
            "cgroup": read_cgroup(pid),
            "ticks": st["utime"] + st["stime"],
            "age": max(0.0, now - (btime + st["starttime"] / CLK_TCK)),
        }
    return snap


# ── 프로세스 계보 (내 세션 보호) ───────────────────────────────────
def ancestors(pid: int, snap: dict[int, dict]) -> set[int]:
    chain, cur, guard = set(), pid, 0
    while cur > 1 and guard < 64:
        chain.add(cur)
        info = snap.get(cur)
        if not info:
            break
        cur = info["ppid"]
        guard += 1
    return chain


def descendants(root: int, snap: dict[int, dict]) -> set[int]:
    children: dict[int, list[int]] = {}
    for p, i in snap.items():
        children.setdefault(i["ppid"], []).append(p)
    out, stack = set(), [root]
    while stack:
        cur = stack.pop()
        for c in children.get(cur, []):
            if c not in out:
                out.add(c)
                stack.append(c)
    return out


# ── 판정 ──────────────────────────────────────────────────────────
def systemd_user_pid(snap: dict[int, dict]) -> int | None:
    """사용자 systemd 매니저 PID. 고아가 재부모화되는 지점."""
    for pid, info in snap.items():
        if info["comm"] == "systemd" and info["ppid"] == 1:
            return pid
    return None


def classify(info: dict, cfg: dict) -> tuple[bool, str]:
    """(후보 여부, 사유)"""
    cmd = info["cmdline"]
    cid = f"{info['comm']} {cmd}"
    for pat in cfg["protect"]["patterns"]:
        if re.search(pat, cid):
            return False, f"protected:{pat}"
    for pat in cfg["targets"]["patterns"]:
        if re.search(pat, cmd) or re.search(pat, info["comm"]):
            return True, f"target:{pat}"
    return False, "분류 대상 아님"


def evaluate(snap: dict[int, dict], snap2: dict[int, dict], cfg: dict, me: int) -> list[dict]:
    g = cfg["general"]
    th = cfg["thresholds"]
    sd = systemd_user_pid(snap)
    protected_pids = set(g.get("protect_pids", []))
    protected_pids |= ancestors(me, snap) | descendants(me, snap) | {me, 1, sd}
    min_age = g["min_age_minutes"] * 60
    min_rss = g["min_rss_mb"] * 1024
    my_uid = os.getuid()
    busy = established_inodes()

    found = []
    for pid, info in snap.items():
        if pid in protected_pids:
            continue
        # 1) 고아 판정
        if sd is None or info["ppid"] != sd:
            continue
        # 2) 분류 판정
        ok, why = classify(info, cfg)
        if not ok or why.startswith("protected"):
            continue
        # 5) 보호: systemd 유닛이 관리하는 프로세스는 절대 건드리지 않는다
        if re.search(r"\.service(\s|$)", info["cgroup"]):
            continue
        if read_uid(pid) != my_uid:
            continue
        # 6) 터미널에 붙어 있으면(= 사용자가 볼 수 있다) 건드리지 않는다
        if info.get("tty_nr", 0) != 0:
            continue
        # 7) 지금 누군가와 통신 중이면 건드리지 않는다
        if holds_established(pid, busy):
            continue
        # 나이 / 크기
        if info["age"] < min_age or info["rss_kb"] < min_rss:
            continue
        # 3) 실측 유휴: 두 스냅샷 사이 CPU 증가 0
        later = snap2.get(pid)
        if later is None:
            continue
        idle_delta = later["ticks"] - info["ticks"]
        if idle_delta > 0:
            continue
        # 4) 누적 CPU 비율
        ratio = info["ticks"] / CLK_TCK / max(info["age"], 1)
        if ratio > th["max_cpu_ratio"]:
            continue
        found.append(
            {
                "pid": pid,
                "comm": info["comm"],
                "age_min": round(info["age"] / 60, 1),
                "rss_mb": round(info["rss_kb"] / 1024, 1),
                "cpu_pct": round(ratio * 100, 2),
                "match": why,
                "cmd": info["cmdline"][:160],
                "score": info["rss_kb"],
            }
        )
    found.sort(key=lambda x: -x["score"])
    return found[: g["max_kills_per_run"]]


# ── 실행 ──────────────────────────────────────────────────────────
def kill_tree(pid: int, cfg: dict) -> tuple[bool, str]:
    snap = snapshot()
    victims = descendants(pid, snap) | {pid}
    for v in victims:
        try:
            os.kill(v, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            return False, "permission denied"
    time.sleep(cfg["general"]["grace_seconds"])
    stragglers = [v for v in victims if (PROC / str(v)).exists()]
    for v in stragglers:
        try:
            os.kill(v, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    time.sleep(0.5)
    left = [v for v in victims if (PROC / str(v)).exists()]
    return not left, f"{len(victims)} procs, 잔존 {len(left)}"


def main() -> int:
    ap = argparse.ArgumentParser(description="방치된 에이전트/개발 서버 잔해 청소")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--dry-run", action="store_true", help="출력만, 종료하지 않음")
    ap.add_argument("--report", action="store_true", help="report 모드 강제")
    ap.add_argument("--json", action="store_true", help="JSON 출력")
    ap.add_argument("--min-rss", type=int, default=None, help="최소 RSS(MB) 덮어쓰기")
    ap.add_argument("--min-age", type=float, default=None, help="최소 나이(분) 덮어쓰기")
    args = ap.parse_args()

    cfg = tomllib.loads(args.config.read_text(encoding="utf-8"))
    if args.min_rss is not None:
        cfg["general"]["min_rss_mb"] = args.min_rss
    if args.min_age is not None:
        cfg["general"]["min_age_minutes"] = args.min_age
    mode = "report" if (args.dry_run or args.report) else cfg["general"]["mode"]
    me = os.getpid()

    t0 = time.time()
    snap1 = snapshot()
    time.sleep(cfg["general"]["idle_sample_seconds"])
    snap2 = snapshot()
    cands = evaluate(snap1, snap2, cfg, me)

    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    results = []
    if mode == "kill":
        for c in cands:
            ok, detail = kill_tree(c["pid"], cfg)
            c["killed"] = ok
            c["detail"] = detail
            results.append(c)
    else:
        for c in cands:
            c["killed"] = False
            c["detail"] = "report-only"
            results.append(c)

    freed = sum(c["rss_mb"] for c in results if c["killed"])
    summary = {
        "started": started,
        "mode": mode,
        "elapsed_s": round(time.time() - t0, 1),
        "candidates": len(cands),
        "killed": sum(1 for c in results if c["killed"]),
        "freed_mb": round(freed, 1),
        "items": results,
    }

    # 로그
    log_dir = args.config.parent / cfg["general"]["log_dir"]
    log_dir.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y-%m-%d")
    with (log_dir / f"sweeper-{day}.log").open("a", encoding="utf-8") as f:
        if not results:
            f.write(f"{started} mode={mode} 후보 0개 (정상)\n")
        for c in results:
            f.write(
                f"{started} mode={mode} pid={c['pid']} {c['comm']} "
                f"age={c['age_min']}m rss={c['rss_mb']}MB "
                f"{'KILLED' if c['killed'] else 'REPORT'} ({c['detail']}) "
                f"match={c['match']} cmd={c['cmd'][:100]}\n"
            )
        f.write(f"{started} 요약: 후보 {summary['candidates']} / 종료 {summary['killed']} / 회수 {summary['freed_mb']}MB\n")
    with (log_dir / "history.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(summary, ensure_ascii=False) + "\n")

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"orphan-sweeper  mode={mode}  후보 {summary['candidates']}개")
        if not results:
            print("  정리할 고아 프로세스 없음")
        for c in results:
            face = "종료" if c["killed"] else "보고"
            print(
                f"  [{face}] pid={c['pid']:<8} {c['comm']:<12} "
                f"age={c['age_min']:>7}m rss={c['rss_mb']:>7}MB cpu={c['cpu_pct']}%"
            )
            print(f"          {c['cmd'][:120]}")
        print(f"  → 종료 {summary['killed']}개 / 메모리 {summary['freed_mb']}MB 회수 / {summary['elapsed_s']}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
