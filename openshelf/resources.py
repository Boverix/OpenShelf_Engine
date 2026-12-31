"""Disk usage monitoring and storage limits."""

import shutil

from . import database
from .errors import ResourceError

GB = 1024 ** 3


def directory_bytes(path):
    total = 0
    for entry in path.rglob("*") if path.exists() else ():
        try:
            if entry.is_file():
                total += entry.stat().st_size
        except FileNotFoundError:
            pass  # a running job renamed or removed it meanwhile
    return total


def free_bytes(path):
    while not path.exists():
        path = path.parent
    return shutil.disk_usage(path).free


def require_space(config, path, needed=0):
    reserve = config.get("storage", "reserve_gb") * GB
    free = free_bytes(path)
    if free - needed < reserve:
        raise ResourceError(
            f"disk reserve reached: {free / GB:.1f} GB free at {path}, "
            f"need {needed / GB:.1f} GB above the {reserve / GB:.0f} GB reserve"
        )


def require_import_capacity(config, conn):
    require_space(config, config.db_path.parent)
    limit = config.get("storage", "max_database_gb") * GB
    used = database.size_bytes(conn)
    if used >= limit:
        raise ResourceError(f"database limit reached: {used / GB:.1f} of {limit / GB:.0f} GB")
