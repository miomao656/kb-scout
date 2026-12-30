#!/usr/bin/env python3
"""Cross-host advisory-lock probe for a candidate shared write-lock path.

Convention for multiple writer hosts:
  1. Every writer uses the same --write-lock-file/KB_WRITE_LOCK_FILE path.
  2. Verify that path is writable and that its lock actually excludes across hosts:
       host A: python3 deploy/lock_probe.py hold /shared/path --seconds 5
       host B: python3 deploy/lock_probe.py expect-blocked /shared/path
     "BLOCKED" (exit 0) means the lock works across the hosts; "ACQUIRED" (exit 1)
     means it does not, so keep a single writer host.

The path must be on a filesystem with reliable POSIX flock (or Windows msvcrt) semantics.
"""
from __future__ import annotations

import argparse
import os
import sys
import time

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None


def _open(path: str) -> int:
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    if msvcrt is not None and os.fstat(fd).st_size == 0:  # pragma: no cover - Windows
        os.write(fd, b"\0")
    return fd


def _lock(fd: int, blocking: bool) -> None:
    if fcntl is not None:
        flags = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, flags)
    elif msvcrt is not None:  # pragma: no cover - Windows
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)


def _unlock(fd: int) -> None:
    if fcntl is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
    elif msvcrt is not None:  # pragma: no cover - Windows
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


def hold(path: str, seconds: float) -> int:
    fd = _open(path)
    try:
        _lock(fd, True)
        print(f"locked {path} for {seconds}s", flush=True)
        time.sleep(seconds)
        _unlock(fd)
        print("unlocked", flush=True)
    finally:
        os.close(fd)
    return 0


def expect_blocked(path: str) -> int:
    fd = _open(path)
    try:
        try:
            _lock(fd, False)
        except (BlockingIOError, OSError) as exc:
            # msvcrt raises OSError(EACCES) when the byte range is locked elsewhere.
            if isinstance(exc, BlockingIOError) or getattr(exc, "errno", None) in (11, 13):
                print(f"BLOCKED: {path} is held by another process (lock works)")
                return 0
            raise
        _unlock(fd)
        print(f"ACQUIRED: {path} was not held by another process (no cross-host exclusion)")
        return 1
    finally:
        os.close(fd)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    h = sub.add_parser("hold", help="hold an exclusive lock for the given duration")
    h.add_argument("path")
    h.add_argument("--seconds", type=float, default=5.0)
    e = sub.add_parser("expect-blocked", help="fail if the lock can be acquired (expected: another host holds it)")
    e.add_argument("path")
    args = p.parse_args(argv)
    if args.cmd == "hold":
        return hold(args.path, args.seconds)
    return expect_blocked(args.path)


if __name__ == "__main__":
    sys.exit(main())
