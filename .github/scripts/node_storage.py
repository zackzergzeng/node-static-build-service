"""Check build space and maintain only this service's log files on Linux."""
import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import stat
import sys
import time

MIB = 1024 ** 2
CHECK = "check-and-build.log"
BACKUP = re.compile(r"check-and-build\.log\.[0-9]{8}T[0-9]{6}\.[0-9]{6}Z")
COMPILER = re.compile(r"build-node-v[0-9]+\.[0-9]+\.[0-9]+-linux-(?:x64|arm64)"
                      r"(?:-local|-custom-[0-9a-f]{16})?\.log")


def setting(name, default, minimum=0):
    value = os.getenv(name, str(default))
    if not re.fullmatch("[0-9]+", value) or int(value) < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return int(value)


def space(work, output, mode, version, plan):
    """Budget unique donor downloads and one shared extraction area."""
    work_mib = setting("MIN_WORK_MIB", 5120)
    out_mib = setting("MIN_OUTPUT_MIB", 512)
    if mode == "repack":
        work_mib = 0
    elif mode == "sources":
        work_mib, out_mib = min(work_mib, 1536), 0
    elif mode != "build":
        raise ValueError(f"unknown disk check: {mode}")
    if work_mib and plan:
        donors = {pin.get("from_node") for pin in plan["dependencies"].values()}
        work_mib += 512 + 256 * len(donors - {None, version})

    # Bind mounts of work/ and output/ can share a free-space pool.
    devices = {}
    for path, required in ((work, work_mib), (output, out_mib)):
        if required:
            devices.setdefault(path.stat().st_dev, []).append((path, required))
    for mounts in devices.values():
        required = sum(size for _, size in mounts)
        stats = os.statvfs(mounts[0][0])
        available = stats.f_bavail * stats.f_frsize // MIB
        paths = ", ".join(str(path) for path, _ in mounts)
        if available < required:
            raise ValueError(f"insufficient space for {mode} on {paths}: "
                             f"need {required} MiB, available {available} MiB")


def regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def change(path, target, preview):
    """The caller holds the directory lock. Respect individual advisory locks too."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            current = path.lstat()
            if not regular(current) or not os.path.samestat(current, os.fstat(fd)):
                return False
            if target and os.path.lexists(target):
                raise FileExistsError(f"refusing to replace existing log {target}")
            if not preview:
                if target:
                    path.rename(target)
                else:
                    path.unlink()
            if target:
                print("Would rotate" if preview else "Rotated", path, "to", target)
            else:
                print("Would remove" if preview else "Removed", path)
            return True
    except (BlockingIOError, FileNotFoundError):
        print(f"Skipped locked or missing log {path}")
        return False


def maintain(directory, preview):
    limit = setting("CHECK_LOG_MAX_MIB", 10) * MIB
    keep = setting("CHECK_LOG_BACKUPS", 5, 1)
    days = setting("BUILD_LOG_RETENTION_DAYS", 30)
    cutoff = time.time() - days * 86400
    backups = []
    rotate = False
    for path in directory.iterdir():
        if path.name != CHECK and not BACKUP.fullmatch(path.name) and not COMPILER.fullmatch(path.name):
            continue
        info = path.lstat()
        if not regular(info):
            continue
        if path.name == CHECK:
            rotate = limit and info.st_size >= limit
        elif BACKUP.fullmatch(path.name):
            backups.append(path)
        elif days and info.st_mtime < cutoff:
            change(path, None, preview)
    if not limit:
        return
    # A single rename preserves the current log even if pruning is interrupted.
    backups.sort(reverse=True)
    if rotate:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        target = directory / f"{CHECK}.{stamp}"
        if change(directory / CHECK, target, preview):
            backups.insert(0, target)
    for path in backups[keep:]:
        change(path, None, preview)


if __name__ == "__main__":
    try:
        match sys.argv[1:]:
            case ["space", work, output, mode, version]:
                space(Path(work), Path(output), mode, version, json.loads(sys.stdin.read().strip() or "{}"))
            case ["logs", directory, flag] if flag in ("0", "1"):
                maintain(Path(directory), flag == "1")
            case _:
                raise ValueError("expected space WORK OUTPUT MODE VERSION or logs DIRECTORY PREVIEW")
    except (OSError, ValueError) as error:
        sys.exit(f"Storage check failed: {error}")
