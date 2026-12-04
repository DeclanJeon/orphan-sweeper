"""recover — 비정상 종료(OOM·크래시 재부팅)한 터미널 에이전트 세션을 새 터미널로 이어받는다.

흐름: scan_agents(살아있는 에이전트) → 장부(agents.json) 갱신 → 사라진 항목 분류
      → 비정상 종료만 pending 에 올려 새 터미널에서 재개(재시도·쿨다운·1회 상한).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import time
from datetime import datetime
from pathlib import Path

PROC = Path("/proc")


# ── 스캔 ───────────────────────────────────────────────────────────
def _read(p: Path) -> str:
    try:
        return p.read_text(errors="replace")
    except OSError:
        return ""


def boot_id() -> str:
    return _read(PROC / "sys/kernel/random/boot_id").strip()


def _stat_fields(pid: int) -> tuple[int, int] | None:
    """(tty_nr, starttime)."""
    raw = _read(PROC / str(pid) / "stat")
    if not raw:
        return None
    rest = raw[raw.rfind(")") + 2:].split()
    try:
        return int(rest[4]), int(rest[19])
    except (IndexError, ValueError):
        return None


def scan_agents(cfg: dict) -> list[dict]:
    """내 uid, (기본) tty 보유, match 일치·exclude 불일치인 에이전트."""
    agents = cfg.get("agents", {})
    rx = {k: (re.compile(v["match"]), re.compile(v["exclude"]) if v.get("exclude") else None,
              v.get("require_tty", True)) for k, v in agents.items()}
    me, bid, found = os.getuid(), boot_id(), []
    for d in PROC.iterdir():
        if not d.name.isdigit():
            continue
        try:
            if d.stat().st_uid != me:
                continue
        except OSError:
            continue
        cmd = _read(d / "cmdline").replace("\0", " ").strip()
        if not cmd:
            continue
        for kind, (m, ex, need_tty) in rx.items():
            if not m.search(cmd) or (ex and ex.search(cmd)):
                continue
            st = _stat_fields(int(d.name))
            if st is None or (need_tty and st[0] == 0):
                continue
            try:
                cwd = os.readlink(d / "cwd")
            except OSError:
                continue
            cg = _read(d / "cgroup").strip().split("\n")[0].partition("::")[2]
            if cfg.get("skip_service_cgroup", True) and cg.endswith(".service"):
                continue  # systemd 서비스가 관리하는 세션은 서비스가 재시작한다
            found.append({"agent": kind, "pid": int(d.name), "starttime": st[1], "cwd": cwd,
                          "cgroup": cg, "boot_id": bid, "cmd": cmd[:160]})
            break
    return found


# ── 증거 ───────────────────────────────────────────────────────────
class JournalEvidence:
    """journalctl 로 OOM·비정상 재부팅 증거를 찾는다 (실패하면 '증거 없음')."""

    def _grep(self, args: list[str]) -> bool:
        try:
            r = subprocess.run(["journalctl", "--no-pager", "-o", "cat", *args],
                               capture_output=True, text=True, timeout=20)
        except (subprocess.SubprocessError, OSError):
            return False
        return r.returncode == 0 and bool(r.stdout.strip())

    def oom(self, pid: int, cgroup: str, since: float) -> bool:
        scope = os.path.basename(cgroup.rstrip("/")) if cgroup else ""
        pat = rf"Killed process {pid} "
        if scope and scope.endswith(".scope"):
            pat += rf"|Killed .*{re.escape(scope)}"
        ts = datetime.fromtimestamp(max(0, since - 60)).strftime("%Y-%m-%d %H:%M:%S")
        return self._grep(["--since", ts, "-g", pat, "-n", "1"])

    def unclean_boot(self, bid: str) -> bool:
        b = bid.replace("-", "")
        shutdown = r"Reached target .*(Shutdown|Reboot|Power-Off)|systemd-shutdown"
        return not self._grep(["-b", b, "-g", shutdown, "-n", "1"])


# ── 장부·분류·복구 ──────────────────────────────────────────────────
def _load(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _save(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(p)


def load_kills(state_dir: Path) -> set[tuple[int, int]]:
    out = set()
    try:
        for line in (state_dir / "kills.jsonl").read_text().splitlines():
            try:
                d = json.loads(line)
                out.add((int(d["pid"]), int(d["starttime"])))
            except (json.JSONDecodeError, KeyError, ValueError):
                continue
    except OSError:
        pass
    return out


def record_kills(state_dir: Path, items: list[tuple[int, int]], now: float | None = None) -> None:
    if not items:
        return
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / "kills.jsonl").open("a") as f:
        for pid, st in items:
            f.write(json.dumps({"pid": pid, "starttime": st, "ts": now or time.time()}) + "\n")


def classify_gone(entry: dict, evidence, kills: set, cur_boot: str) -> tuple[str, bool]:
    if (entry["pid"], entry["starttime"]) in kills:
        return "swept", False
    if entry.get("boot_id") and entry["boot_id"] != cur_boot:
        return ("reboot-unclean", True) if evidence.unclean_boot(entry["boot_id"]) else ("reboot", False)
    if evidence.oom(entry["pid"], entry.get("cgroup", ""), entry.get("last_seen", 0)):
        return "oom", True
    return "exited", False


def build_terminal_cmd(cfg: dict, entry: dict) -> list[str]:
    resume = cfg["agents"][entry["agent"]]["resume"]
    cmd = f"cd {shlex.quote(entry['cwd'])} && {resume}"
    tpl = cfg.get("terminal") or ["ptyxis", "--new-window", "-d", "{cwd}", "--", "bash", "-lc", "{cmd}; exec bash"]
    return [t.replace("{cwd}", entry["cwd"]).replace("{cmd}", cmd) for t in tpl]


def desktop_env() -> dict:
    """사용자 서비스에는 DISPLAY 등이 없으므로 데스크톱 프로세스에서 빌려온다."""
    env = dict(os.environ)
    keys = ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY")
    if env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
        return env
    me = os.getuid()
    for d in PROC.iterdir():
        if not d.name.isdigit():
            continue
        try:
            if d.stat().st_uid != me or "gnome-shell" not in _read(d / "comm"):
                continue
            raw = (d / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        for kv in raw:
            k, _, v = kv.partition(b"=")
            if k.decode(errors="ignore") in keys:
                env[k.decode()] = v.decode(errors="replace")
        break
    return env


def spawn_terminal(cfg: dict, entry: dict) -> bool:
    env = desktop_env()
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return False
    try:
        subprocess.Popen(build_terminal_cmd(cfg, entry), env=env, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


def step(cfg: dict, state_dir: Path, now: float | None = None, scan=None, evidence=None,
         kills: set | None = None, boot_id: str | None = None, spawn=None) -> dict:
    """한 번의 감시 주기. 반환: {registered, gone, recovered, skipped, pending}."""
    now = now if now is not None else time.time()
    scan = scan or scan_agents
    evidence = evidence or JournalEvidence()
    spawn = spawn or spawn_terminal
    kills = load_kills(state_dir) if kills is None else kills
    cur_boot = boot_id if boot_id is not None else globals()["boot_id"]()
    out = {"registered": 0, "gone": [], "recovered": [], "skipped": [], "pending": 0}
    if not cfg.get("enabled", True):
        return out

    reg_path, pend_path = state_dir / "agents.json", state_dir / "pending.json"
    reg, pending = _load(reg_path), _load(pend_path)
    live = scan(cfg)
    live_keys = {f"{a['pid']}:{a['starttime']}" for a in live}

    for key in [k for k in reg if k not in live_keys]:
        entry = reg.pop(key)
        reason, abnormal = classify_gone(entry, evidence, kills, cur_boot)
        out["gone"].append({"pid": entry["pid"], "agent": entry["agent"], "cwd": entry["cwd"],
                            "reason": reason, "abnormal": abnormal})
        if abnormal:
            pending[key] = {**entry, "reason": reason, "attempts": 0, "last_try": 0, "gone_at": now}

    for a in live:
        key = f"{a['pid']}:{a['starttime']}"
        reg[key] = {**reg.get(key, {}), **a, "first_seen": reg.get(key, {}).get("first_seen", now), "last_seen": now}
    out["registered"] = len(live)

    live_pairs = {(a["agent"], a["cwd"]) for a in live}
    done = 0
    cap = int(cfg.get("max_per_run", 3))
    retries = int(cfg.get("max_retries", 2))
    cooldown = float(cfg.get("cooldown_minutes", 30)) * 60
    for key in list(pending):
        p = pending[key]
        if (p["agent"], p["cwd"]) in live_pairs:  # 이미 되살아남(수동 재시작 또는 이전 복구 성공)
            del pending[key]
            out["skipped"].append({"pid": p["pid"], "why": "already-running"})
            continue
        if p["attempts"] >= retries:
            del pending[key]
            out["skipped"].append({"pid": p["pid"], "why": "max-retries"})
            continue
        if p["last_try"] and now - p["last_try"] < cooldown:
            continue
        if done >= cap:
            continue
        p["attempts"] += 1
        p["last_try"] = now
        done += 1
        ok = spawn(cfg, p)
        out["recovered"].append({"pid": p["pid"], "agent": p["agent"], "cwd": p["cwd"],
                                 "reason": p["reason"], "spawned": bool(ok), "attempt": p["attempts"]})
    out["pending"] = len(pending)
    _save(reg_path, reg)
    _save(pend_path, pending)
    return out
