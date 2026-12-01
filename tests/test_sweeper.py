#!/usr/bin/env python3
"""orphan-sweeper 동작 검증 — 진짜 고아를 만들어 3개 게이트를 확인한다.

시나리오:
  A  고아 + 분류대상        → 종료되어야 함
  B  고아 + 분류대상 아님   → 살아야 함 (아무거나 죽이지 않는다)
  C  분류대상 + 부모 살아있음 → 살아야 함 (내 작업은 건드리지 않는다)

실행: python3 tests/test_sweeper.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SWEEPER = ROOT / "sweeper.py"


def pid_alive(pid: int) -> bool:
    return Path(f"/proc/{pid}").exists()


def reap(pid: int) -> None:
    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        pass


def spawn(argv0: str, detached: bool) -> tuple[int, subprocess.Popen | None]:
    """argv0 문자열로 보이는 sleep 프로세스를 만든다.

    detached=True  → setsid -f : 부모가 즉시 죽어 systemd로 재부모화 (진짜 고아)
    detached=False → Popen    : 부모(이 테스트 프로세스)가 살아 있음
    """
    argv = ["bash", "-c", f"exec -a {argv0} sleep 600"]
    null = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not detached:
        proc = subprocess.Popen(argv, **null)
        time.sleep(0.2)
        return proc.pid, proc

    subprocess.run(["setsid", "-f", *argv], check=False, **null)
    want = f"{argv0} 600"
    for _ in range(60):
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode().strip()
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
            if cmd == want:
                return int(d.name), None
        time.sleep(0.05)
    raise RuntimeError(f"{argv0} 프로세스를 찾지 못함")


def main() -> int:
    cfg = ROOT / "config.toml"
    tmpdir = tempfile.mkdtemp(prefix="sweeper-test-")
    test_cfg = Path(tmpdir) / "config.toml"
    text = cfg.read_text(encoding="utf-8")
    text = text.replace("min_age_minutes = 60", "min_age_minutes = 0")
    text = text.replace('log_dir = "logs"', f'log_dir = "{tmpdir}/logs"')
    # 테스트가 실제 시스템 프로세스를 평가·종료하지 않도록 [targets]를 테스트 전용으로 교체
    start, end = text.index("[targets]"), text.index("[protect]")
    text = text[:start] + "[targets]\npatterns = ['fake-workspace-mcp']\n\n" + text[end:]
    test_cfg.write_text(text, encoding="utf-8")

    a, _ = spawn("fake-workspace-mcp", detached=True)
    print(f"  A(고아+대상)      pid={a}", flush=True)
    b, _ = spawn("harmless-sleeper", detached=True)
    print(f"  B(고아+비대상)     pid={b}", flush=True)
    c, cproc = spawn("fake-workspace-mcp-child", detached=False)
    print(f"  C(대상+부모생존)   pid={c}", flush=True)
    time.sleep(0.3)

    checks: list[tuple[str, bool]] = []
    try:
        print("  · dry-run 실행", flush=True)
        out = subprocess.run(
            [sys.executable, str(SWEEPER), "--config", str(test_cfg),
             "--min-rss", "0", "--min-age", "0", "--json",
             "--dry-run"],
            capture_output=True, text=True, timeout=60,
        )
        dry = json.loads(out.stdout)
        dry_pids = {i["pid"] for i in dry["items"]}
        checks.append(("dry-run이 A를 후보로 잡음", a in dry_pids))
        checks.append(("dry-run이 B를 후보에서 제외", b not in dry_pids))
        checks.append(("dry-run이 C를 후보에서 제외", c not in dry_pids))
        checks.append(("dry-run은 아무것도 죽이지 않음", pid_alive(a)))

        print("  · 실제 종료 실행", flush=True)
        out = subprocess.run(
            [sys.executable, str(SWEEPER), "--config", str(test_cfg),
             "--min-rss", "0", "--min-age", "0", "--json"],
            capture_output=True, text=True, timeout=60,
        )
        res = json.loads(out.stdout)
        killed_pids = {i["pid"] for i in res["items"] if i["killed"]}
        time.sleep(0.5)
        checks.append(("실제 실행이 A를 종료", a in killed_pids and not pid_alive(a)))
        checks.append(("B는 살아남음", pid_alive(b)))
        checks.append(("C는 살아남음", pid_alive(c)))
        checks.append(("로그 파일 생성", (Path(tmpdir) / "logs" / "history.jsonl").exists()))
        checks.append(("대상이 테스트 프로세스로 한정됨", set(killed_pids) == {a}))
        checks.append(
            (
                "회수량에 스왑 포함",
                res["freed_mb"] == round(res["freed_rss_mb"] + res["freed_swap_mb"], 1),
            )
        )

        # 멱등성: 이미 지운 뒤 다시 돌려도 후보 0
        print("  · 멱등성 재실행", flush=True)
        out = subprocess.run(
            [sys.executable, str(SWEEPER), "--config", str(test_cfg),
             "--min-rss", "0", "--min-age", "0", "--json", "--dry-run"],
            capture_output=True, text=True, timeout=60,
        )
        again = json.loads(out.stdout)
        checks.append(("재실행 시 A 재검출 없음", a not in {i["pid"] for i in again["items"]}))

        # PID 재사용 방어: starttime이 다른(= 다른 프로세스) 경우 종료하지 않는다
        import importlib.util

        spec = importlib.util.spec_from_file_location("sw", SWEEPER)
        sw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sw)
        cfg_obj = __import__("tomllib").loads(test_cfg.read_text(encoding="utf-8"))
        target, tproc = spawn("fake-workspace-mcp", detached=False)
        time.sleep(0.2)
        ok, detail = sw.kill_tree(target, cfg_obj, expected_starttime=1)
        checks.append(("PID 재사용 감지 시 종료 거부", (not ok) and pid_alive(target)))
        reap(target)
        try:
            tproc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            tproc.kill()

        # 로그 회전: 1MB 넘는 로그를 두고 돌리면 .1로 밀려야 한다
        logdir = Path(tmpdir) / "logs"
        big = logdir / f"sweeper-{time.strftime('%Y-%m-%d')}.log"
        big.write_text("x" * (2 * 1024 * 1024), encoding="utf-8")
        subprocess.run(
            [sys.executable, str(SWEEPER), "--config", str(test_cfg),
             "--min-rss", "0", "--min-age", "0", "--json", "--dry-run"],
            capture_output=True, text=True, timeout=60,
        )
        checks.append(("1MB 초과 로그 회전", (logdir / "sweeper.log.1").exists()))
    finally:
        for p in (a, b, c):
            reap(p)
        if cproc is not None:
            try:
                cproc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                cproc.kill()

    ok = True
    for name, passed in checks:
        print(f"  [{'PASS' if passed else 'FAIL'}] {name}")
        ok &= passed
    print(f"\n{'전체 통과' if ok else '실패 있음'} ({sum(p for _, p in checks)}/{len(checks)})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
