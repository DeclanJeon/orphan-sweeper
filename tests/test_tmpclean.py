#!/usr/bin/env python3
"""tmpclean 검증 — 임시 디렉터리만 사용, 실제 /tmp는 건드리지 않는다."""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tmpclean  # noqa: E402

results: list[tuple[str, bool]] = []


def check(name: str, ok: bool) -> None:
    results.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")


def mk(root: Path, rel: str, size: int = 10, age_h: float = 0) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * size)
    t = time.time() - age_h * 3600
    os.utime(p, (t, t))
    return p


CFG = {"enabled": True, "min_age_hours": 24, "pressure_pct": 70, "pressure_age_hours": 2,
       "target_pct": 60, "max_removals": 1000, "protect_names": [r"^tmux-", r"^\.X11-unix$"],
       "exclude": [r"keepme"]}

with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    old = mk(root, "old.txt", age_h=48)
    new = mk(root, "new.txt", age_h=1)
    prot = mk(root, "tmux-1000/default", age_h=48)
    excl = mk(root, "keepme.log", age_h=48)
    nested = mk(root, "a/b/c.bin", age_h=48)

    outside = Path(tempfile.mkdtemp())
    victim = mk(outside, "victim.txt", age_h=48)
    link = root / "lnk"
    link.symlink_to(outside)
    os.utime(link, (time.time() - 48 * 3600,) * 2, follow_symlinks=False)

    held = mk(root, "held.db", age_h=48)
    fh = held.open("rb")

    r = tmpclean.clean(CFG, root=root, usage_pct=lambda: 10.0, dry_run=True)
    check("dry-run은 아무것도 지우지 않는다", old.exists() and r["removed"] >= 1 and r["freed_mb"] >= 0)

    r = tmpclean.clean(CFG, root=root, usage_pct=lambda: 10.0)
    check("오래된 파일 삭제", not old.exists() and not nested.exists())
    check("새 파일 보존", new.exists())
    check("보호 이름 보존", prot.exists())
    check("exclude 패턴 보존", excl.exists())
    check("열린 파일 보존", held.exists())
    check("심볼릭 링크 대상(밖)은 지우지 않는다", victim.exists())
    check("심볼릭 링크 자체는 정리", not link.is_symlink())
    check("빈 디렉터리 정리", not (root / "a").exists())
    fh.close()
    check("summary 필드", {"removed", "freed_mb", "pressure"} <= set(r))

with tempfile.TemporaryDirectory() as td:
    root = Path(td)
    big = mk(root, "big.bin", size=5000, age_h=3)
    small = mk(root, "small.bin", size=10, age_h=3)
    young = mk(root, "young.bin", size=9000, age_h=0.5)
    calls = {"n": 0}

    def usage() -> float:
        calls["n"] += 1
        return 80.0 if big.exists() else 50.0

    r = tmpclean.clean(CFG, root=root, usage_pct=usage)
    check("압박 모드: 2시간 초과 큰 파일부터 삭제", not big.exists() and r["pressure"] is True)
    check("압박 해소되면 중단(작은 파일 보존)", small.exists())
    check("압박 모드에서도 2시간 미만은 보존", young.exists())

check("disabled면 아무것도 안 함", tmpclean.clean({**CFG, "enabled": False}, root=Path("/nonexistent"), usage_pct=lambda: 99.0)["removed"] == 0)

failed = [n for n, ok in results if not ok]
print(f"\n{'전체 통과' if not failed else '실패 ' + str(len(failed)) + '건'} ({len(results) - len(failed)}/{len(results)})")
sys.exit(1 if failed else 0)
