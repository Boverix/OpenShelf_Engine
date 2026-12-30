"""Streaming readers.

A reader yields one item per record: a dict, or a RecordError for a record that
cannot be parsed. A damaged stream (truncated gzip, broken XML) raises
FatalImportError so the dataset is never mistaken for complete.
"""

import gzip
import io
import zlib
from pathlib import Path

from ..errors import OpenShelfError

FORMATS = ("jsonl", "json", "csv", "tsv", "xml")


class FatalImportError(OpenShelfError):
    pass


class RecordError:
    def __init__(self, category, description):
        self.category = category
        self.description = description[:300]


def detect_format(path):
    """Return (format, compressed) from the file name."""
    suffixes = [s.lower().lstrip(".") for s in Path(path).suffixes]
    compressed = bool(suffixes) and suffixes[-1] == "gz"
    if compressed:
        suffixes.pop()
    name = suffixes[-1] if suffixes else ""
    name = {"ndjson": "jsonl", "rdf": "xml"}.get(name, name)
    if name not in FORMATS:
        raise OpenShelfError(f"cannot tell the format of {Path(path).name}; use --format")
    return name, compressed


class Reader:
    def __init__(self, path, fmt, max_record_bytes, record_tags=()):
        self.path = Path(path)
        self.format = fmt
        self.max_record_bytes = max_record_bytes
        self.record_tags = tuple(record_tags)
        self.total_bytes = self.path.stat().st_size
        self._raw = None

    @property
    def position(self):
        """Bytes of the (possibly compressed) file consumed so far."""
        if self._raw is None or self._raw.closed:
            return 0
        return self._raw.tell()

    def __iter__(self):
        from . import csv as csv_reader, jsonfile, jsonl, tsv, xml

        modules = {"jsonl": jsonl, "json": jsonfile, "csv": csv_reader, "tsv": tsv, "xml": xml}
        with open(self.path, "rb") as raw:
            self._raw = raw
            magic = raw.read(2)
            raw.seek(0)
            stream = gzip.GzipFile(fileobj=raw) if magic == b"\x1f\x8b" else io.BufferedReader(raw)
            try:
                yield from modules[self.format].records(stream, self)
            except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
                raise FatalImportError(f"compressed stream is damaged: {exc}") from exc
            finally:
                if not stream.closed:
                    stream.close()


def open_reader(path, fmt=None, max_record_bytes=8 * 1024 * 1024, record_tags=()):
    return Reader(path, fmt or detect_format(path)[0], max_record_bytes, record_tags)
