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
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import recover  # noqa: E402
import swapreclaim  # noqa: E402
import tmpclean  # noqa: E402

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


def read_swap_kb(pid: int) -> int:
    """스왑에 밀려나 있는 크기. 실제 회수량은 RSS보다 이게 중요하다."""
    try:
        for line in (PROC / str(pid) / "status").read_text().splitlines():
            if line.startswith("VmSwap:"):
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
            "swap_kb": read_swap_kb(pid),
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


def evaluate(snaps: list[dict], cfg: dict, me: int) -> list[dict]:
    """snaps[0] 기준 평가 + 모든 스냅샷에서 CPU 증가가 0이어야 유효."""
    snap = snaps[0]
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
        if not ok:
            continue
        # 5) 보호: systemd 유닛이 관리하는 프로세스는 절대 건드리지 않는다
        if not safe_basic(info, my_uid):
            continue
        # 6) 지금 누군가와 통신 중이면 건드리지 않는다
        if holds_established(pid, busy):
            continue
        # 나이 / 크기
        if info["age"] < min_age or info["rss_kb"] < min_rss:
            continue
        # 3) 실측 유휴: 모든 샘플 구간에서 CPU 증가 0
        idle = True
        for later_snap in snaps[1:]:
            later = later_snap.get(pid)
            if later is None or later["ticks"] != info["ticks"]:
                idle = False
                break
        if not idle:
            continue
        # 4) 누적 CPU 비율
        ratio = info["ticks"] / CLK_TCK / max(info["age"], 1)
        if ratio > th["max_cpu_ratio"]:
            continue
        found.append(
            {
                "pid": pid,
                "comm": info["comm"],
                "starttime": info["starttime"],
                "age_min": round(info["age"] / 60, 1),
                "rss_mb": round(info["rss_kb"] / 1024, 1),
                "swap_mb": round(info["swap_kb"] / 1024, 1),
                "cpu_pct": round(ratio * 100, 2),
                "match": why,
                "cmd": info["cmdline"][:160],
                "score": info["rss_kb"] + info["swap_kb"],
            }
        )
    found.sort(key=lambda x: -x["score"])
    return found[: g["max_kills_per_run"]]


# ── 실행 ──────────────────────────────────────────────────────────
def kill_tree(pid: int, cfg: dict, expected_starttime: int | None = None) -> tuple[bool, str]:
    """victim 트리를 종료한다. PID 재사용과 자손 범위를 먼저 검증한다."""
    st = read_stat(pid)
    if st is None:
        return False, "이미 사라짐"
    if expected_starttime is not None and st["starttime"] != expected_starttime:
        # 평가 후 사이에 PID가 재사용됨 → 엉뚱한 프로세스를 죽일 뻔했다
        return False, "PID 재사용 감지 — 중단"

    snap = snapshot()
    my_uid = os.getuid()
    all_kids = descendants(pid, snap)
    kids = {c for c in all_kids if safe_basic(snap[c], my_uid)}
    skipped = len(all_kids) - len(kids)
    victims = kids | {pid}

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
    note = f", 보호로 제외 {skipped}" if skipped else ""
    return not left, f"{len(victims)} procs 잔존 {len(left)}{note}"


def safe_basic(info: dict, my_uid: int, require_no_tty: bool = True) -> bool:
    """종료 전 최소 안전 검사. tmux 모드에서는 pty가 살아있으므로 tty 검사를 빼되,
    무인 세션(클라이언트 0)이라는 별도 조건으로 대신한다."""
    if re.search(r"\.service(\s|$)", info["cgroup"]):
        return False
    if require_no_tty and info.get("tty_nr", 0) != 0:
        return False
    if read_uid(info["pid"]) != my_uid:
        return False
    return True


def tmux_panes() -> list[dict]:
    """현재 tmux 창 목록. tmux가 없거나 서버가 없으면 빈 목록."""
    if shutil.which("tmux") is None:
        return []
    fmt = "#{session_name}\t#{session_attached}\t#{pane_pid}\t#{pane_current_command}\t#{pane_activity}"
    try:
        out = subprocess.run(
            ["tmux", "list-panes", "-a", "-F", fmt],
            capture_output=True, text=True, timeout=10,
        )
    except (subprocess.SubprocessError, OSError):
        return []
    if out.returncode != 0:
        return []
    panes = []
    for line in out.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        try:
            panes.append(
                {
                    "session": parts[0],
                    "attached": int(parts[1] or 0),
                    "pane_pid": int(parts[2]),
                    "command": parts[3],
                    "activity": int(parts[4] or 0),
                }
            )
        except ValueError:
            continue
    return panes


def evaluate_tmux(snaps: list[dict], cfg: dict, me: int) -> list[dict]:
    """부모가 살아있지만 아무도 안 보는 tmux 세션의 에이전트를 후보로 만든다.

    pty가 살아 있으므로 게이트 6(tty)을 쓸 수 없다. 대신 아래를 요구한다.
      1) 세션에 붙은 클라이언트가 0명
      2) pane_activity가 idle_hours 이상 오래됨
      3) 대상 분류에 걸리고, 샘플 전체에서 CPU 증가 0
    """
    tcfg = cfg.get("tmux", {})
    if not tcfg.get("enabled", False):
        return []
    panes = tmux_panes()
    if not panes:
        return []

    snap = snaps[0]
    g = cfg["general"]
    now = time.time()
    idle_after = float(tcfg.get("idle_hours", 6)) * 3600
    my_uid = os.getuid()
    protected = set(g.get("protect_pids", [])) | ancestors(me, snap) | descendants(me, snap) | {me, 1}
    agent_patterns = tcfg.get("patterns", [])

    found: dict[int, dict] = {}
    for pane in panes:
        if pane["attached"] > 0:
            continue
        if pane["activity"] and now - pane["activity"] < idle_after:
            continue
        # 주의: pane_current_command 가 "fish"여도 그 안에서 에이전트가 돌 수 있다.
        # 대상 판정은 아래 분류(classify + tmux patterns)가 하므로 셸 이름으로 거르지 않는다.
        tree = descendants(pane["pane_pid"], snap) | {pane["pane_pid"]}
        for pid in tree:
            if pid in found or pid in protected:
                continue
            info = snap.get(pid)
            if info is None:
                continue
            ok, why = classify(info, cfg)
            if not ok:
                continue
            # tmux 모드는 에이전트 세션만 — 사용자가 직접 띄운 서버는 건드리지 않는다
            if agent_patterns and not any(
                re.search(p, info["cmdline"]) or re.search(p, info["comm"]) for p in agent_patterns
            ):
                continue
            if not safe_basic(info, my_uid, require_no_tty=False):
                continue
            if info["age"] < g["min_age_minutes"] * 60:
                continue
            if any(s.get(pid, {}).get("ticks") != info["ticks"] for s in snaps[1:]):
                continue
            found[pid] = {
                "pid": pid,
                "comm": info["comm"],
                "starttime": info["starttime"],
                "age_min": round(info["age"] / 60, 1),
                "rss_mb": round(info["rss_kb"] / 1024, 1),
                "swap_mb": round(info["swap_kb"] / 1024, 1),
                "cpu_pct": round(info["ticks"] / CLK_TCK / max(info["age"], 1) * 100, 2),
                "match": f"tmux[{pane['session']}]:{why}",
                "cmd": info["cmdline"][:160],
                "score": info["rss_kb"] + info["swap_kb"],
                "source": "tmux",
            }
    return sorted(found.values(), key=lambda x: -x["score"])


def mem_summary() -> dict:
    """메모리·스왑 압박 상태."""
    info = {}
    try:
        for line in (PROC / "meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
                info[key] = int(rest.split()[0])  # kB
    except (FileNotFoundError, PermissionError):
        return {}
    total = info.get("SwapTotal", 0)
    used = total - info.get("SwapFree", 0)
    return {
        "swap_total_mb": round(total / 1024),
        "swap_used_mb": round(used / 1024),
        "swap_used_pct": round(used / total * 100, 1) if total else 0.0,
        "available_mb": round(info.get("MemAvailable", 0) / 1024),
    }


def notify(title: str, body: str, cfg: dict) -> None:
    if not cfg["general"].get("notify", False):
        return
    if shutil.which("notify-send") is None or not os.environ.get("DISPLAY"):
        return
    try:
        subprocess.run(
            ["notify-send", "-a", "orphan-sweeper", "-i", "utilities-system-monitor", title, body],
            timeout=5, capture_output=True,
        )
    except (subprocess.SubprocessError, OSError):
        pass


def print_stats(log_dir: Path) -> int:
    """history.jsonl 집계."""
    hist = log_dir / "history.jsonl"
    if not hist.exists():
        print("실행 기록 없음") 
        return 0
    runs = []
    for line in hist.read_text(encoding="utf-8").splitlines():
        try:
            runs.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if not runs:
        print("실행 기록 없음")
        return 0

    killed = sum(r.get("killed", 0) for r in runs)
    freed = sum(r.get("freed_mb", 0) for r in runs)
    freed_swap = sum(r.get("freed_swap_mb", 0) for r in runs)
    hit_runs = sum(1 for r in runs if r.get("killed", 0) > 0)
    print(f"실행 {len(runs)}회 (종료가 발생한 실행 {hit_runs}회)")
    print(f"  누적 종료 {killed} 프로세스 / 회수 {freed:.0f}MB (스왑 {freed_swap:.0f}MB)")
    print(f"  마지막 실행: {runs[-1].get('started', '?')} — mode={runs[-1].get('mode')}, 후보 {runs[-1].get('candidates')}개")

    per_day: dict[str, list] = {}
    for r in runs:
        per_day.setdefault(str(r.get("started", ""))[:10], []).append(r)
    print("\n  날짜        실행  종료  회수")
    for day in sorted(per_day)[-10:]:
        rs = per_day[day]
        print(f"  {day}  {len(rs):>4}  {sum(x.get('killed', 0) for x in rs):>4}  "
              f"{sum(x.get('freed_mb', 0) for x in rs):>5.0f}MB")

    counts: dict[str, int] = {}
    for r in runs:
        for it in r.get("items", []):
            if it.get("killed"):
                counts[it.get("match", "?").split(":")[0]] = counts.get(it.get("match", "?").split(":")[0], 0) + 1
    if counts:
        print("\n  자주 잡힌 분류")
        for k, v in sorted(counts.items(), key=lambda x: -x[1])[:6]:
            print(f"    {v:>4}회  {k}")
    return 0


def run_recover_only(cfg: dict, state_dir: Path, log_dir: Path, args) -> int:
    """5분 타이머용: 에이전트 소멸 감지와 복구만 수행한다."""
    if args.dry_run:  # 임시 상태 복사본으로 판정만 — 장부·재시도 횟수를 오염시키지 않는다
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            if state_dir.exists():
                shutil.copytree(state_dir, tmp, dirs_exist_ok=True)
            res = recover.step(cfg["recover"], Path(tmp), spawn=lambda c, e: False)
        print("(dry-run: 복구 터미널을 열지 않음)")
    else:
        res = recover.step(cfg["recover"], state_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"{now} 에이전트 소멸: {g['agent']} pid={g['pid']} {g['cwd']} → {g['reason']}" for g in res.get("gone", [])]
    lines += [f"{now} 에이전트 복구: {g['agent']} {g['cwd']} 시도{g['attempt']} {'OK' if g['spawned'] else '실패(터미널 없음)'}"
              for g in res.get("recovered", [])]
    if lines:
        with (log_dir / f"sweeper-{now[:10]}.log").open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"recover  감시 {res.get('registered', 0)}개 / 소멸 {len(res.get('gone', []))} / "
              f"복구 {len(res.get('recovered', []))} / 대기 {res.get('pending', 0)}")
        for g in res.get("gone", []):
            print(f"  소멸 {g['agent']} {g['cwd']} → {g['reason']}{' (복구 대상)' if g['abnormal'] else ''}")
    if res.get("recovered"):
        notify("orphan-sweeper", f"에이전트 세션 {len(res['recovered'])}개 복구 시도", cfg)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="방치된 에이전트/개발 서버 잔해 청소")
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--dry-run", action="store_true", help="출력만, 종료하지 않음")
    ap.add_argument("--report", action="store_true", help="report 모드 강제")
    ap.add_argument("--json", action="store_true", help="JSON 출력")
    ap.add_argument("--min-rss", type=int, default=None, help="최소 RSS(MB) 덮어쓰기")
    ap.add_argument("--min-age", type=float, default=None, help="최소 나이(분) 덮어쓰기")
    ap.add_argument("--stats", action="store_true", help="누적 통계만 출력하고 종료")
    ap.add_argument("--no-tmux", action="store_true", help="tmux 무인 세션 정리 비활성")
    ap.add_argument("--no-notify", action="store_true", help="데스크톱 알림 비활성")
    ap.add_argument("--no-tmpclean", action="store_true", help="/tmp 청소 비활성")
    ap.add_argument("--no-recover", action="store_true", help="에이전트 세션 복구 비활성")
    ap.add_argument("--no-swap", action="store_true", help="스왑 회수 비활성")
    ap.add_argument("--recover-only", action="store_true", help="세션 복구 감시만 실행(5분 타이머용)")
    args = ap.parse_args()

    cfg = tomllib.loads(args.config.read_text(encoding="utf-8"))
    cfg.setdefault("tmux", {})
    for sec in ("tmpclean", "recover", "swap"):
        cfg.setdefault(sec, {"enabled": False})  # 섹션이 없으면 꺼 둔다(테스트·구버전 config 안전)
    log_dir = args.config.parent / cfg["general"]["log_dir"]
    state_dir = args.config.parent / cfg["general"].get("state_dir", "state")

    if args.stats:
        return print_stats(log_dir)

    if args.min_rss is not None:
        cfg["general"]["min_rss_mb"] = args.min_rss
    if args.min_age is not None:
        cfg["general"]["min_age_minutes"] = args.min_age
    if args.no_tmux:
        cfg["tmux"]["enabled"] = False
    if args.no_notify:
        cfg["general"]["notify"] = False
    if args.no_tmpclean:
        cfg["tmpclean"]["enabled"] = False
    if args.no_recover:
        cfg["recover"]["enabled"] = False
    if args.no_swap:
        cfg["swap"]["enabled"] = False

    if args.recover_only:
        return run_recover_only(cfg, state_dir, log_dir, args)

    # 모드 결정 + 첫 도입 안전장치(report_until)
    mode = "report" if (args.dry_run or args.report) else cfg["general"]["mode"]
    armed_until = str(cfg["general"].get("report_until", "") or "").strip()
    today = datetime.now().strftime("%Y-%m-%d")
    force_report = bool(armed_until) and today <= armed_until
    if force_report:
        mode = "report"
    me = os.getpid()

    t0 = time.time()
    n_samples = max(2, int(cfg["general"].get("idle_samples", 3)))
    snaps = [snapshot()]
    for _ in range(n_samples - 1):
        time.sleep(cfg["general"]["idle_sample_seconds"])
        snaps.append(snapshot())

    # 고아 후보 + (옵션) 무인 tmux 세션 후보 — pid 중복은 고아 쪽 우선
    cands = evaluate(snaps, cfg, me)
    for c in cands:
        c.setdefault("source", "orphan")
    seen = {c["pid"] for c in cands}
    cands += [c for c in evaluate_tmux(snaps, cfg, me) if c["pid"] not in seen]
    cands.sort(key=lambda x: -x["score"])
    cands = cands[: cfg["general"]["max_kills_per_run"]]

    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    results = []
    if mode == "kill":
        for c in cands:
            ids = [c["pid"], *descendants(c["pid"], snaps[-1])]
            recover.record_kills(state_dir, [(p, snaps[-1][p]["starttime"]) for p in ids if p in snaps[-1]])
            ok, detail = kill_tree(c["pid"], cfg, c.get("starttime"))
            c["killed"] = ok
            c["detail"] = detail
            results.append(c)
    else:
        for c in cands:
            c["killed"] = False
            c["detail"] = "report-only"
            results.append(c)

    freed_rss = sum(c["rss_mb"] for c in results if c["killed"])
    freed_swap = sum(c["swap_mb"] for c in results if c["killed"])
    freed = freed_rss + freed_swap

    # ── 신규 모듈: /tmp 청소 → 세션 복구 감시 → 스왑 회수 ──
    dry = mode != "kill"
    tmp_res = tmpclean.clean(cfg["tmpclean"], dry_run=dry)
    rec_res = recover.step(cfg["recover"], state_dir) if cfg["recover"].get("enabled", True) and not dry else {}
    mem = mem_summary()
    swap_res = swapreclaim.reclaim(cfg["swap"], mem, state_dir, dry_run=dry) if mem else {}
    if swap_res.get("attempted"):
        mem = mem_summary()
    warnings = []
    if force_report:
        warnings.append(f"report_until={armed_until} 기간이라 보고만 수행")
    swap_warn = float(cfg["general"].get("swap_warn_pct", 90))
    if mem and mem["swap_used_pct"] >= swap_warn:
        warnings.append(
            f"스왑 {mem['swap_used_pct']}% 사용 ({mem['swap_used_mb']}MB) — "
            f"자동 회수 결과: {swap_res.get('reason', '-')}"
        )
    for g in rec_res.get("recovered", []):
        warnings.append(f"에이전트 세션 복구 시도: {g['agent']} {g['cwd']} ({g['reason']}, {'성공' if g['spawned'] else '터미널 열기 실패'})")

    summary = {
        "started": started,
        "mode": mode,
        "samples": n_samples,
        "elapsed_s": round(time.time() - t0, 1),
        "candidates": len(cands),
        "killed": sum(1 for c in results if c["killed"]),
        "freed_mb": round(freed, 1),
        "freed_rss_mb": round(freed_rss, 1),
        "freed_swap_mb": round(freed_swap, 1),
        "tmux_enabled": bool(cfg["tmux"].get("enabled", False)),
        "tmpclean": tmp_res,
        "recover": rec_res,
        "swap": swap_res,
        "mem": mem,
        "warnings": warnings,
        "items": results,
    }

    # 로그
    log_dir.mkdir(parents=True, exist_ok=True)
    day = datetime.now().strftime("%Y-%m-%d")
    log_file = log_dir / f"sweeper-{day}.log"
    max_bytes = int(cfg["general"].get("log_max_bytes", 1_048_576))
    if log_file.exists() and log_file.stat().st_size > max_bytes:
        rotated = log_dir / "sweeper.log.1"
        rotated.unlink(missing_ok=True)
        log_file.rename(rotated)
    with log_file.open("a", encoding="utf-8") as f:
        if not results:
            f.write(f"{started} mode={mode} 후보 0개 (정상)\n")
        for c in results:
            f.write(
                f"{started} mode={mode} pid={c['pid']} {c['comm']} "
                f"age={c['age_min']}m rss={c['rss_mb']}MB swap={c['swap_mb']}MB "
                f"{'KILLED' if c['killed'] else 'REPORT'} ({c['detail']}) "
                f"match={c['match']} cmd={c['cmd'][:100]}\n"
            )
        f.write(
            f"{started} 요약: 후보 {summary['candidates']} / 종료 {summary['killed']} / "
            f"회수 {summary['freed_mb']}MB (RSS {summary['freed_rss_mb']} + 스왑 {summary['freed_swap_mb']})\n"
        )
        if tmp_res.get("removed"):
            f.write(f"{started} /tmp 청소: {tmp_res['removed']}건 / {tmp_res['freed_mb']}MB "
                    f"({'DRY' if dry else 'DONE'}, 압박={tmp_res['pressure']})\n")
        if swap_res.get("attempted"):
            f.write(f"{started} 스왑 회수: ok={swap_res.get('ok')} {swap_res.get('detail', '')}\n")
        for g in rec_res.get("gone", []):
            f.write(f"{started} 에이전트 소멸: {g['agent']} pid={g['pid']} {g['cwd']} → {g['reason']}\n")
        for w in warnings:
            f.write(f"{started} 경고: {w}\n")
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
                f"age={c['age_min']:>7}m rss={c['rss_mb']:>7}MB swap={c['swap_mb']:>6}MB cpu={c['cpu_pct']}%"
            )
            print(f"          {c['cmd'][:120]}")
        print(f"  → 종료 {summary['killed']}개 / 회수 {summary['freed_mb']}MB "
              f"(RSS {summary['freed_rss_mb']} + 스왑 {summary['freed_swap_mb']}) / {summary['elapsed_s']}s")
        if tmp_res.get("removed"):
            print(f"  /tmp  {'(dry) ' if dry else ''}{tmp_res['removed']}건 / {tmp_res['freed_mb']}MB 정리"
                  f"{' [압박 모드]' if tmp_res['pressure'] else ''}")
        if swap_res:
            print(f"  스왑  {'회수 실행' if swap_res.get('attempted') else '건너뜀'}: {swap_res.get('reason')}")
        for w in warnings:
            print(f"  ⚠️  {w}")

    # 알리미: 종료가 있었거나 경고가 있을 때만
    if summary["killed"] or warnings:
        body = f"{summary['killed']}개 종료 · {summary['freed_mb']:.0f}MB 회수"
        if warnings:
            body += "\n" + "\n".join(warnings[:2])
        notify("orphan-sweeper", body, cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
