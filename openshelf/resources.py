"""Disk usage monitoring and storage limits."""

import shutil

from .errors import ResourceError

GB = 1024 ** 3


def database_bytes(config):
    base = config.db_path
    return sum(p.stat().st_size for p in (base, base.with_name(base.name + "-wal")) if p.exists())


def directory_bytes(path):
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.exists() else 0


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


def require_import_capacity(config):
    require_space(config, config.db_path.parent)
    limit = config.get("storage", "max_database_gb") * GB
    used = database_bytes(config)
    if used >= limit:
        raise ResourceError(f"database limit reached: {used / GB:.1f} of {limit / GB:.0f} GB")
