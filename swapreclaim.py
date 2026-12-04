"""swapreclaim — 조건이 맞을 때만 root 래퍼로 스왑을 RAM으로 되돌린다."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

WRAPPER = "/usr/local/sbin/orphan-sweeper-swap"
DEFAULTS = {
    "enabled": True,
    "trigger_pct": 30,       # 스왑 사용률이 이 이상일 때만
    "ram_factor": 1.5,       # 가용 RAM >= 스왑 사용량 * factor + headroom
    "headroom_mb": 2048,
    "max_psi": 10.0,         # PSI memory some avg10 상한(%)
    "cooldown_hours": 6,
}


def psi_some_avg10(path: str = "/proc/pressure/memory") -> float:
    try:
        for line in Path(path).read_text().splitlines():
            if line.startswith("some"):
                return float(dict(kv.split("=") for kv in line.split()[1:])["avg10"])
    except (OSError, KeyError, ValueError):
        pass
    return 0.0


def decide(cfg: dict, mem: dict, psi: float, last_run: float, now: float) -> tuple[bool, str]:
    c = {**DEFAULTS, **(cfg or {})}
    if not c["enabled"]:
        return False, "disabled"
    if not mem or not mem.get("swap_total_mb"):
        return False, "스왑 없음"
    if mem["swap_used_pct"] < c["trigger_pct"]:
        return False, f"스왑 {mem['swap_used_pct']}% < {c['trigger_pct']}%"
    need = mem["swap_used_mb"] * c["ram_factor"] + c["headroom_mb"]
    if mem["available_mb"] < need:
        return False, f"가용 RAM {mem['available_mb']}MB < 필요 {need:.0f}MB"
    if psi >= c["max_psi"]:
        return False, f"메모리 압박 PSI {psi} >= {c['max_psi']}"
    if last_run and now - last_run < c["cooldown_hours"] * 3600:
        return False, "쿨다운 중"
    return True, "조건 충족"


def reclaim(cfg: dict, mem: dict, state_dir: Path, dry_run: bool = False, now: float | None = None,
            psi=None, runner=None) -> dict:
    now = now if now is not None else time.time()
    state = state_dir / "swap.json"
    try:
        last = float(json.loads(state.read_text()).get("last_run", 0))
    except (OSError, json.JSONDecodeError, ValueError):
        last = 0.0
    ok, why = decide(cfg, mem, (psi or psi_some_avg10)(), last, now)
    out = {"attempted": False, "ok": None, "reason": why, "before_mb": mem.get("swap_used_mb") if mem else None}
    if not ok:
        return out
    if dry_run:
        out["reason"] = f"{why} (dry-run: 실행 안 함)"
        return out
    runner = runner or (lambda: subprocess.run(["sudo", "-n", WRAPPER], capture_output=True, text=True, timeout=420))
    out["attempted"] = True
    try:
        r = runner()
        out["ok"] = r.returncode == 0
        out["detail"] = (r.stdout + r.stderr).strip()[-300:]
        if r.returncode != 0 and "password" in out["detail"].lower():
            out["reason"] = "sudoers 래퍼 미설치 — ./install.sh --with-swap"
    except (subprocess.SubprocessError, OSError) as e:
        out["ok"], out["detail"] = False, str(e)
    if out["ok"]:  # 실패(래퍼 미설치 등)는 쿨다운을 걸지 않는다 — 설치 직후 바로 동작해야 함
        state_dir.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"last_run": now, "ok": True}))
    return out
