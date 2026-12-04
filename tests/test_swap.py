#!/usr/bin/env python3
"""swap 검증 — 판정 로직과 래퍼 스크립트(스텁 swapoff/swapon, 가짜 meminfo). 실제 스왑은 건드리지 않는다."""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import swapreclaim  # noqa: E402

results: list[tuple[str, bool]] = []


def check(name: str, ok: bool) -> None:
    results.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")


MEM = {"swap_total_mb": 8192, "swap_used_mb": 3000, "swap_used_pct": 36.6, "available_mb": 9000}
C = {}
check("조건 충족 시 실행", swapreclaim.decide(C, MEM, 0.0, 0, 1e9)[0])
check("스왑 사용률 낮으면 안 함", not swapreclaim.decide(C, {**MEM, "swap_used_pct": 5}, 0.0, 0, 1e9)[0])
check("가용 RAM 부족하면 안 함", not swapreclaim.decide(C, {**MEM, "available_mb": 5000}, 0.0, 0, 1e9)[0])
check("메모리 압박(PSI)이면 안 함", not swapreclaim.decide(C, MEM, 25.0, 0, 1e9)[0])
check("쿨다운 중이면 안 함", not swapreclaim.decide(C, MEM, 0.0, 1e9 - 3600, 1e9)[0])
check("disabled", not swapreclaim.decide({"enabled": False}, MEM, 0.0, 0, 1e9)[0])

with tempfile.TemporaryDirectory() as sd:
    calls = []

    class R:
        returncode, stdout, stderr = 0, "ok", ""

    out = swapreclaim.reclaim(C, MEM, Path(sd), psi=lambda: 0.0, runner=lambda: (calls.append(1) or R()))
    check("reclaim: 러너 호출·상태 기록", out["attempted"] and out["ok"] and (Path(sd) / "swap.json").exists())
    out = swapreclaim.reclaim(C, MEM, Path(sd), psi=lambda: 0.0, runner=lambda: (calls.append(1) or R()))
    check("reclaim: 쿨다운 때문에 두 번째는 건너뜀", not out["attempted"] and len(calls) == 1)
    class F:
        returncode, stdout, stderr = 1, "", "sudo: a password is required"

    with tempfile.TemporaryDirectory() as sd2:
        out = swapreclaim.reclaim(C, MEM, Path(sd2), psi=lambda: 0.0, runner=lambda: F())
        check("reclaim: 실패는 쿨다운을 기록하지 않음", out["ok"] is False and not (Path(sd2) / "swap.json").exists())
    out = swapreclaim.reclaim(C, MEM, Path(sd) / "x", dry_run=True, psi=lambda: 0.0, runner=lambda: 1 / 0)
    check("reclaim: dry-run은 실행 안 함", not out["attempted"])


def run_wrapper(meminfo: str, swapoff_rc: int) -> tuple[int, list[str]]:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        log = td / "calls.log"
        (td / "meminfo").write_text(meminfo)
        for name, rc in (("swapoff", swapoff_rc), ("swapon", 0)):
            f = td / name
            f.write_text(f"#!/bin/sh\necho {name} >> {log}\nexit {rc}\n")
            f.chmod(f.stat().st_mode | stat.S_IEXEC)
        script = (ROOT / "bin/orphan-sweeper-swap").read_text()
        script = (script.replace("MEMINFO=/proc/meminfo", f"MEMINFO={td}/meminfo")
                  .replace("SWAPOFF=swapoff", f"SWAPOFF={td}/swapoff")
                  .replace("SWAPON=swapon", f"SWAPON={td}/swapon"))
        w = td / "wrapper.sh"
        w.write_text(script)
        w.chmod(0o755)
        rc = subprocess.run([str(w)], capture_output=True).returncode
        return rc, (log.read_text().split() if log.exists() else [])


def meminfo(avail_mb, used_mb, total_mb=8192):
    return (f"MemAvailable: {avail_mb * 1024} kB\nSwapTotal: {total_mb * 1024} kB\n"
            f"SwapFree: {(total_mb - used_mb) * 1024} kB\n")


rc, calls = run_wrapper(meminfo(9000, 3000), 0)
check("래퍼: 조건 충족 시 swapoff→swapon", rc == 0 and calls == ["swapoff", "swapon"])
rc, calls = run_wrapper(meminfo(4000, 3000), 0)
check("래퍼: RAM 부족하면 swapoff 호출 안 함", rc == 75 and calls == [])
rc, calls = run_wrapper(meminfo(9000, 3000), 1)
check("래퍼: swapoff 실패해도 swapon 으로 복구", rc != 0 and calls == ["swapoff", "swapon"])
rc, calls = run_wrapper(meminfo(9000, 0), 0)
check("래퍼: 스왑 사용 0이면 아무것도 안 함", rc == 0 and calls == [])
check("래퍼: 인자를 받으면 거부", subprocess.run([str(ROOT / "bin/orphan-sweeper-swap"), "x"], capture_output=True).returncode == 64)

failed = [n for n, ok in results if not ok]
print(f"\n{'전체 통과' if not failed else '실패 ' + str(len(failed)) + '건'} ({len(results) - len(failed)}/{len(results)})")
sys.exit(1 if failed else 0)
