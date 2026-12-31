"""Configuration loading and validation.

The core has no third-party dependencies, so config.yaml is read by a parser for
the small YAML subset it needs: nested mappings of scalar values. Anything else
(lists, multi-line strings, anchors) is rejected rather than guessed at.
"""

import os
from pathlib import Path

from .errors import OpenShelfError

DEFAULTS = {
    "system": {"name": "OpenShelf", "mode": "production", "timezone": "UTC"},
    # "path" locates lock files (and an old SQLite database to migrate);
    # journal_mode and cache_size_mb are left over from SQLite and ignored.
    "database": {"url": "dbname=openshelf", "schema": "openshelf", "path": "data/openshelf.db",
                 "journal_mode": "WAL", "cache_size_mb": 64},
    "imports": {
        "batch_size": 500,
        "max_batch_size": 5000,
        "max_parallel_jobs": 1,
        "checkpoint_interval": 500,
        "resume_enabled": True,
        "max_error_ratio": 0.5,
        "error_check_min_records": 200,
        "max_logged_errors": 10000,
        "max_record_mb": 8,
    },
    "storage": {
        "archive_dir": "archives",
        "document_dir": "storage/documents",
        "temporary_dir": "storage/temporary",
        "backup_dir": "data/backups",
        "reserve_gb": 20,
        "max_archives_gb": 250,
        "max_database_gb": 130,
    },
    "fetch": {
        "max_file_gb": 20,
        "timeout_seconds": 120,
        "retries": 5,
        "request_delay_seconds": 3,
        "contact": "",
    },
    "api": {"host": "127.0.0.1", "port": 8750, "token_file": "data/api.token"},
    "p2p": {"dir": "data/p2p", "host": "127.0.0.1", "port": 8751, "max_records_per_sync": 100000,
            "probation_records": 1000, "flag_quorum": 2, "mirror": True, "blocked_words": ""},
    "telegram": {"token_file": "data/telegram.token", "allowed_chats": "",
                 "api_url": "https://api.telegram.org"},
    "progress": {"update_interval_seconds": 3, "detailed_logging": True},
    "logging": {"level": "INFO", "directory": "logs"},
}


def _scalar(text):
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "~"):
        return None
    for convert in (int, float):
        try:
            return convert(text)
        except ValueError:
            pass
    if text[0] in "[{&*|>\"'":
        raise ValueError(f"unsupported YAML value: {text}")
    return text


def parse_simple_yaml(text):
    root = {}
    stack = [(-1, root)]
    pending = None  # (indent, mapping) opened by a "key:" line
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if "\t" in line[: indent + 1] or stripped.startswith("- ") or ":" not in stripped:
            raise OpenShelfError(f"config line {number}: expected 'key: value'")
        if pending and indent > pending[0]:
            stack.append(pending)
        pending = None
        while stack[-1][0] >= indent:
            stack.pop()
        expected = 0 if len(stack) == 1 else None
        if expected == 0 and indent != 0:
            raise OpenShelfError(f"config line {number}: unexpected indentation")
        key, _, value = stripped.partition(":")
        value = value.strip()
        if value.startswith("#"):
            value = ""
        elif value[:1] in ("'", '"'):
            # A quoted value may be followed by a comment; "#" inside it is text.
            end = value.find(value[0], 1)
            rest = value[end + 1:].strip() if end > 0 else ""
            if end > 0 and (not rest or rest.startswith("#")):
                value = value[: end + 1]
        else:
            value = value.split(" #", 1)[0].strip()
        parent = stack[-1][1]
        if value:
            try:
                parent[key.strip()] = _scalar(value)
            except ValueError as exc:
                raise OpenShelfError(f"config line {number}: {exc}") from exc
        else:
            child = parent[key.strip()] = {}
            pending = (indent, child)
    return root


class Config:
    def __init__(self, data, base_dir, file=None):
        self.file = file
        self.data = data
        self.base_dir = Path(base_dir).resolve()

    def get(self, section, key):
        return self.data[section][key]

    def path(self, section, key):
        value = Path(self.data[section][key]).expanduser()
        return value if value.is_absolute() else self.base_dir / value

    @property
    def db_path(self):
        return self.path("database", "path")

    def directories(self):
        yield self.db_path.parent
        for key in ("archive_dir", "document_dir", "temporary_dir", "backup_dir"):
            yield self.path("storage", key)
        yield self.path("logging", "directory")


def _validate(data):
    if type(data["telegram"]["allowed_chats"]) is int:  # a single unquoted chat number
        data["telegram"]["allowed_chats"] = str(data["telegram"]["allowed_chats"])
    for section, defaults in DEFAULTS.items():
        for key, default in defaults.items():
            value = data[section][key]
            if isinstance(default, bool):
                valid = isinstance(value, bool)
            elif isinstance(default, (int, float)):
                valid = isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0
            else:
                valid = isinstance(value, str) and (value != "" or default == "")
            if not valid:
                raise OpenShelfError(f"config {section}.{key}: invalid value {value!r}")
    imports = data["imports"]
    for key in ("batch_size", "max_batch_size", "checkpoint_interval", "max_record_mb"):
        if not isinstance(imports[key], int) or imports[key] < 1:
            raise OpenShelfError(f"config imports.{key}: must be a positive integer")
    if not isinstance(data["api"]["port"], int) or data["api"]["port"] > 65535:
        raise OpenShelfError("config api.port: must be a port number")
    if not isinstance(data["fetch"]["retries"], int):
        raise OpenShelfError("config fetch.retries: must be an integer")
    if imports["batch_size"] > imports["max_batch_size"]:
        raise OpenShelfError("config imports.batch_size exceeds imports.max_batch_size")
    if imports["max_parallel_jobs"] != 1:
        raise OpenShelfError("config imports.max_parallel_jobs: only 1 is supported")
    if data["logging"]["level"].upper() not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
        raise OpenShelfError("config logging.level: DEBUG, INFO, WARNING, ERROR or CRITICAL")
    p2p = data["p2p"]
    for key in ("port", "max_records_per_sync", "probation_records", "flag_quorum"):
        if not isinstance(p2p[key], int) or p2p[key] < 1:
            raise OpenShelfError(f"config p2p.{key}: must be a positive integer")


def load_config(path=None):
    """Load path, else $OPENSHELF_CONFIG, else ./config.yaml, else defaults.

    Relative paths inside the file are resolved against the file's directory.
    """
    explicit = path or os.environ.get("OPENSHELF_CONFIG")
    candidate = Path(explicit or "config.yaml")
    user = {}
    base = Path.cwd()
    used = None
    if candidate.is_file():
        used = candidate.resolve()
        user = parse_simple_yaml(candidate.read_text(encoding="utf-8"))
        base = candidate.resolve().parent
    elif explicit:
        raise OpenShelfError(f"config file not found: {candidate}")
    data = {section: dict(values) for section, values in DEFAULTS.items()}
    user.pop("downloads", None)  # older files have it; OpenShelf downloads no documents
    for section, values in user.items():
        if section not in data or not isinstance(values, dict):
            raise OpenShelfError(f"config: unknown section {section!r}")
        for key, value in values.items():
            if key not in data[section]:
                raise OpenShelfError(f"config: unknown setting {section}.{key}")
            data[section][key] = value
    _validate(data)
    return Config(data, base, used)
