"""Container-safe entrypoint ensuring persistent data directory permissions."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _drop_privileges_if_docker_root() -> None:
    """When started as root inside Linux container, ensure /data is writable by tradescout user."""
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() != 0:
        return

    try:
        import pwd
    except ImportError:
        return

    try:
        pw = pwd.getpwnam("tradescout")
    except KeyError:
        return

    data_dir = Path(os.environ.get("TRADESCOUT_DATA_DIR", "/data")).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)
    os.chown(data_dir, pw.pw_uid, pw.pw_gid)
    for item in data_dir.iterdir():
        try:
            os.chown(item, pw.pw_uid, pw.pw_gid)
        except OSError:
            pass

    os.setgid(pw.pw_gid)
    os.setuid(pw.pw_uid)


def main(argv: list[str] | None = None) -> int:
    _drop_privileges_if_docker_root()
    from tradescout.server import main as server_main

    return server_main(argv)


if __name__ == "__main__":
    sys.exit(main())
