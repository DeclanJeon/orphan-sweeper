#!/usr/bin/env python3
"""recover 검증 — 합성 /proc 대신 scan·evidence·spawn을 주입한다. 실제 프로세스·터미널을 건드리지 않는다."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import recover  # noqa: E402

results: list[tuple[str, bool]] = []


def check(name: str, ok: bool) -> None:
    results.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")


class Ev:
    def __init__(self, oom=False, unclean=False):
        self._oom, self._unclean = oom, unclean

    def oom(self, pid, cgroup, since):
        return self._oom

    def unclean_boot(self, boot_id):
        return self._unclean


def agent(pid, cwd="/w/a", kind="pi", st=100, boot="B1"):
    return {"agent": kind, "pid": pid, "starttime": st, "cwd": cwd, "cgroup": f"/x/vte-spawn-{pid}.scope", "boot_id": boot}


CFG = {"enabled": True, "max_retries": 2, "cooldown_minutes": 30, "max_per_run": 3,
       "agents": {"pi": {"match": r"(^|/)pi( |$)", "resume": "pi -c"}}}


def run_step(sd, live, ev, kills=(), now=1000.0, boot="B1", spawned=None, cfg=CFG):
    spawned = spawned if spawned is not None else []
    r = recover.step(cfg, Path(sd), now=now, scan=lambda c: live, evidence=ev,
                     kills=set(kills), boot_id=boot, spawn=lambda c, e: (spawned.append(e) or True))
    return r, spawned


# 1. 장부 등록
with tempfile.TemporaryDirectory() as sd:
    run_step(sd, [agent(1)], Ev())
    reg = json.loads((Path(sd) / "agents.json").read_text())
    check("살아있는 에이전트를 장부에 기록", any(v["pid"] == 1 for v in reg.values()))

# 2. OOM → 복구
with tempfile.TemporaryDirectory() as sd:
    run_step(sd, [agent(1)], Ev())
    r, sp = run_step(sd, [], Ev(oom=True), now=1100)
    check("OOM으로 사라지면 복구", len(sp) == 1 and sp[0]["cwd"] == "/w/a" and sp[0]["agent"] == "pi")

# 3. sweeper가 죽임 → 복구 안 함
with tempfile.TemporaryDirectory() as sd:
    run_step(sd, [agent(1)], Ev())
    r, sp = run_step(sd, [], Ev(oom=True), kills={(1, 100)}, now=1100)
    check("sweeper가 종료한 세션은 복구하지 않음", sp == [])

# 4. 정상 종료 → 복구 안 함
with tempfile.TemporaryDirectory() as sd:
    run_step(sd, [agent(1)], Ev())
    r, sp = run_step(sd, [], Ev(), now=1100)
    check("증거 없는 종료(사용자 종료)는 복구하지 않음", sp == [])

# 5. 재부팅
with tempfile.TemporaryDirectory() as sd:
    run_step(sd, [agent(1, boot="B1")], Ev())
    r, sp = run_step(sd, [], Ev(unclean=True), now=1100, boot="B2")
    check("비정상 재부팅 후 복구", len(sp) == 1)
with tempfile.TemporaryDirectory() as sd:
    run_step(sd, [agent(1, boot="B1")], Ev())
    r, sp = run_step(sd, [], Ev(unclean=False), now=1100, boot="B2")
    check("정상 재부팅은 복구하지 않음", sp == [])

# 6. 같은 cwd·종류 이미 실행 중
with tempfile.TemporaryDirectory() as sd:
    run_step(sd, [agent(1)], Ev())
    r, sp = run_step(sd, [agent(2, st=200)], Ev(oom=True), now=1100)
    check("같은 cwd에 이미 새 에이전트가 있으면 건너뜀", sp == [])

# 7. 재시도·쿨다운
with tempfile.TemporaryDirectory() as sd:
    sp = []
    run_step(sd, [agent(1)], Ev())
    run_step(sd, [], Ev(oom=True), now=1100, spawned=sp)
    run_step(sd, [], Ev(), now=1200, spawned=sp)
    check("쿨다운 중에는 재시도하지 않음", len(sp) == 1)
    run_step(sd, [], Ev(), now=1100 + 31 * 60, spawned=sp)
    check("쿨다운 후 재시도", len(sp) == 2)
    run_step(sd, [], Ev(), now=1100 + 70 * 60, spawned=sp)
    run_step(sd, [], Ev(), now=1100 + 140 * 60, spawned=sp)
    check("max_retries 초과하면 중단", len(sp) == 2)

# 8. 1회 최대 3개
with tempfile.TemporaryDirectory() as sd:
    live = [agent(i, cwd=f"/w/{i}", st=i) for i in range(1, 6)]
    run_step(sd, live, Ev())
    r, sp = run_step(sd, [], Ev(oom=True), now=1100)
    check("1회 최대 max_per_run개만 복구", len(sp) == 3)
    r, sp2 = run_step(sd, [], Ev(), now=1200)
    check("나머지는 다음 실행에서 복구", len(sp2) == 2)

# 9. 실제 /proc 스캔
with tempfile.TemporaryDirectory() as td:
    p = subprocess.Popen(["bash", "-c", "exec -a fakeagent-zz9 sleep 30"], cwd=td,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.3)
    cfg = {"agents": {"fake": {"match": r"^fakeagent-zz9( |$)", "resume": "x", "require_tty": False}}}
    found = recover.scan_agents(cfg)
    p.kill()
    p.wait()
    check("/proc 스캔이 에이전트·cwd를 찾음", any(a["pid"] == p.pid and a["cwd"] == os.path.realpath(td) for a in found))
    cfg2 = {"agents": {"fake": {"match": r"^fakeagent-zz9( |$)", "resume": "x"}}}
    p = subprocess.Popen(["bash", "-c", "exec -a fakeagent-zz9 sleep 30"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    time.sleep(0.3)
    found = recover.scan_agents(cfg2)
    p.kill()
    p.wait()
    check("tty 없는 프로세스는 기본적으로 제외", not any(a["pid"] == p.pid for a in found))

# 10. 터미널 명령 구성
cmd = recover.build_terminal_cmd({"terminal": ["term", "-d", "{cwd}", "--", "bash", "-lc", "{cmd}; exec bash"],
                                  "agents": CFG["agents"]}, {"agent": "pi", "cwd": "/w/a b"})
check("터미널 명령에 cwd·재개 명령 치환", cmd[2] == "/w/a b" and "pi -c" in cmd[-1] and "'/w/a b'" in cmd[-1])

failed = [n for n, ok in results if not ok]
print(f"\n{'전체 통과' if not failed else '실패 ' + str(len(failed)) + '건'} ({len(results) - len(failed)}/{len(results)})")
sys.exit(1 if failed else 0)
