"""tmpclean — /tmp(tmpfs=RAM)의 오래된 내 파일을 안전하게 정리한다.

안전 규칙
  · 내 uid 소유 + /tmp와 같은 파일시스템만, lstat 기준(심볼릭 링크는 따라가지 않는다)
  · 일반 파일·심볼릭 링크·빈 디렉터리만 지운다 (소켓·FIFO·장치는 건드리지 않는다)
  · 어떤 프로세스든 열고 있거나(fd·mmap·cwd) 하는 경로는 지우지 않는다
  · 최상위 보호 이름·exclude 패턴은 지나친다
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import time
from pathlib import Path

PROC = Path("/proc")
DEFAULTS = {
    "enabled": True,
    "min_age_hours": 24,
    "pressure_pct": 70,
    "pressure_age_hours": 2,
    "target_pct": 60,
    "max_removals": 5000,
    "protect_names": [
        r"^tmux-", r"^\.X11-unix$", r"^\.ICE-unix$", r"^\.font-unix$", r"^ssh-", r"^systemd-",
        r"^snap-private-tmp$", r"^\.XIM-unix$", r"^orphan-sweeper", r"^\.org\.chromium\.",
    ],
    "exclude": [],
}


def tmp_usage_pct(root: Path = Path("/tmp")) -> float:
    u = shutil.disk_usage(root)
    return round(u.used / u.total * 100, 1) if u.total else 0.0


def open_paths() -> set[str]:
    """모든 프로세스가 열고 있는 경로(fd·mmap·cwd)."""
    held: set[str] = set()
    for d in PROC.iterdir():
        if not d.name.isdigit():
            continue
        try:
            held.add(os.readlink(d / "cwd"))
        except OSError:
            pass
        try:
            for fd in os.scandir(d / "fd"):
                try:
                    held.add(os.readlink(fd.path))
                except OSError:
                    pass
        except OSError:
            pass
        try:
            for line in (d / "maps").read_text(errors="replace").splitlines():
                parts = line.split(None, 5)
                if len(parts) == 6 and parts[5].startswith("/"):
                    held.add(parts[5].replace(" (deleted)", ""))
        except OSError:
            pass
    return held


def _ancestors(path: str, root: Path) -> list[str]:
    out, cur = [], path
    while cur and cur != str(root) and cur.startswith(str(root)):
        out.append(cur)
        cur = os.path.dirname(cur)
    return out


def clean(cfg: dict, root: Path = Path("/tmp"), usage_pct=None, dry_run: bool = False,
          now: float | None = None) -> dict:
    cfg = {**DEFAULTS, **(cfg or {})}
    out = {"removed": 0, "freed_mb": 0.0, "pressure": False, "usage_before": None, "usage_after": None}
    if not cfg["enabled"] or not root.exists():
        return out

    usage_pct = usage_pct or (lambda: tmp_usage_pct(root))
    now = now or time.time()
    out["usage_before"] = usage_pct()
    pressure = out["usage_before"] >= float(cfg["pressure_pct"])
    out["pressure"] = pressure
    age_limit = float(cfg["pressure_age_hours" if pressure else "min_age_hours"]) * 3600

    protect = [re.compile(p) for p in cfg["protect_names"]]
    exclude = [re.compile(p) for p in cfg["exclude"]]
    uid, dev = os.getuid(), root.stat().st_dev
    held = open_paths()

    def skipped(path: str, name: str, top: bool) -> bool:
        if top and any(p.search(name) for p in protect):
            return True
        return any(p.search(path) for p in exclude) or path in held

    def old_enough(st: os.stat_result) -> bool:
        # 심볼릭 링크는 읽기만 해도 atime이 갱신되므로 mtime만 본다
        last = st.st_mtime if stat.S_ISLNK(st.st_mode) else max(st.st_mtime, st.st_atime)
        return now - last > age_limit

    files: list[tuple[str, int]] = []
    dirs: list[tuple[str, bool]] = []  # (path, 이미 충분히 오래됨)
    for cur, dnames, fnames in os.walk(root, topdown=True, followlinks=False):
        top = Path(cur) == root
        keep = []
        for dn in dnames:
            p = os.path.join(cur, dn)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):  # 디렉터리를 가리키는 링크 → 링크 자체만 후보
                fnames.append(dn)
                continue
            if st.st_dev != dev or skipped(p, dn, top):
                continue
            keep.append(dn)
            dirs.append((p, st.st_uid == uid and old_enough(st)))
        dnames[:] = keep
        for fn in fnames:
            p = os.path.join(cur, fn)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if st.st_uid != uid or st.st_dev != dev or skipped(p, fn, top):
                continue
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
                continue
            if old_enough(st):
                files.append((p, st.st_size if stat.S_ISREG(st.st_mode) else 0))

    if pressure:
        files.sort(key=lambda x: -x[1])

    cap = int(cfg["max_removals"])
    freed = 0
    for p, size in files:
        if out["removed"] >= cap:
            break
        if pressure and out["removed"] and not dry_run and usage_pct() < float(cfg["target_pct"]):
            break
        if not dry_run:
            try:
                os.unlink(p)
            except OSError:
                continue
        out["removed"] += 1
        freed += size
        if pressure and not dry_run and usage_pct() < float(cfg["target_pct"]):
            break

    if not dry_run:  # 빈 디렉터리: 깊은 것부터
        touched = {os.path.dirname(p) for p, _ in files[: out["removed"]]}
        touched = {a for t in touched for a in _ancestors(t, root)}
        for p, old in sorted(dirs, key=lambda x: -x[0].count("/")):
            if p in held or not (old or p in touched):
                continue
            try:
                os.rmdir(p)
            except OSError:
                pass

    out["freed_mb"] = round(freed / 1048576, 2)
    out["usage_after"] = usage_pct() if not dry_run else out["usage_before"]
    return out
