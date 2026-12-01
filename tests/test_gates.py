#!/usr/bin/env python3
"""게이트 단위 테스트 — 게이트 5·6·7과 무인 tmux 모듈을 실제로 검증한다.

  게이트 5  systemd 유닛(cgroup .service) 프로세스는 거부
  게이트 6  터미널에 붙은(tty_nr != 0) 프로세스는 거부
  게이트 7  ESTABLISHED 소켓을 가진 프로세스는 거부
  tmux      무인(클라이언트 0) 세션의 에이전트는 후보로 잡고,
            같은 pane의 일반 서버는 잡지 않는다

실행: python3 tests/test_gates.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SWEEPER = ROOT / "sweeper.py"

spec = importlib.util.spec_from_file_location("sw", SWEEPER)
sw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sw)

checks: list[tuple[str, bool]] = []


def check(name: str, passed: bool) -> None:
    checks.append((name, bool(passed)))


# ── 게이트 5·6 ────────────────────────────────────────────────────
uid = os.getuid()
base = {"pid": os.getpid(), "comm": "x", "cmdline": "x", "tty_nr": 0, "cgroup": "0::/user.slice/x"}

check("게이트5: cgroup .service 는 거부", sw.safe_basic({**base, "cgroup": "0::/user.slice/a.service"}, uid) is False)
check("게이트5: 일반 scope 는 통과", sw.safe_basic(base, uid) is True)
check("게이트6: tty 붙은 프로세스 거부", sw.safe_basic({**base, "tty_nr": 34816}, uid) is False)
check("게이트6: tmux 모드(tty 허용)에서는 통과", sw.safe_basic({**base, "tty_nr": 34816}, uid, require_no_tty=False) is True)
check("보호: 다른 uid 거부", sw.safe_basic(base, uid + 1) is False)

# ── 게이트 7 (ESTABLISHED) ─────────────────────────────────────────
srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("127.0.0.1", 0))
srv.listen(1)
check("게이트7: 연결 전에는 ESTABLISHED 없음", sw.holds_established(os.getpid(), sw.established_inodes()) is False)
cli = socket.create_connection(srv.getsockname())
conn, _ = srv.accept()
time.sleep(0.1)
check("게이트7: 연결 후 ESTABLISHED 감지", sw.holds_established(os.getpid(), sw.established_inodes()) is True)
conn.close()
cli.close()
srv.close()

# ── 무인 tmux 세션 모듈 ───────────────────────────────────────────
SESSION = "sweeper-gate-test"
HAVE_TMUX = sw.shutil.which("tmux") is not None
tmux_ok = False
if HAVE_TMUX:
    subprocess.run(["tmux", "kill-session", "-t", SESSION], capture_output=True)
    made = subprocess.run(
        ["tmux", "new-session", "-d", "-s", SESSION,
         "bash -c 'exec -a fake-workspace-mcp sleep 300'"],
        capture_output=True, text=True,
    )
    if made.returncode == 0:
        time.sleep(1.2)
        cfg = sw.tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
        cfg["general"]["min_age_minutes"] = 0
        cfg["general"]["min_rss_mb"] = 0
        cfg["tmux"]["idle_hours"] = 0
        snaps = [sw.snapshot()]
        time.sleep(0.6)
        snaps.append(sw.snapshot())
        found = sw.evaluate_tmux(snaps, cfg, os.getpid())
        tmux_ok = True
        check("tmux: 무인 세션의 에이전트를 후보로 잡음",
              any(c["source"] == "tmux" and f"tmux[{SESSION}]" in c["match"] for c in found))

        # 같은 pane 에 일반 서버를 하나 더 띄워도 후보가 되지 않아야 한다
        subprocess.run(
            ["tmux", "new-window", "-t", SESSION, "bash -c 'exec -a plain-dev-server sleep 300'"],
            capture_output=True,
        )
        time.sleep(1.2)
        snaps2 = [sw.snapshot()]
        time.sleep(0.6)
        snaps2.append(sw.snapshot())
        found2 = sw.evaluate_tmux(snaps2, cfg, os.getpid())
        check("tmux: 일반 서버는 후보에서 제외", not any("plain-dev-server" in c["cmd"] for c in found2))
    subprocess.run(["tmux", "kill-session", "-t", SESSION], capture_output=True)

if not HAVE_TMUX:
    check("tmux 미설치 → 모듈 테스트 건너뜀(실패 아님)", True)

ok = True
for name, passed in checks:
    print(f"  [{'PASS' if passed else 'FAIL'}] {name}")
    ok &= passed
print(f"\n{'전체 통과' if ok else '실패 있음'} ({sum(p for _, p in checks)}/{len(checks)})")
raise SystemExit(0 if ok else 1)
