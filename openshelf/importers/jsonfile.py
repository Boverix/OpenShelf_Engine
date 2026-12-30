"""Incremental JSON: a top-level array, or an object with an "items" array."""

import io
import json
import re

from .base import FatalImportError, RecordError

CHUNK = 65536


def records(stream, reader):
    with io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace") as text:
        yield from _elements(text, reader)


def _elements(text, reader):
    decoder = json.JSONDecoder()
    buffer = text.read(CHUNK).lstrip()
    if buffer.startswith("["):
        buffer = buffer[1:]
    elif buffer.startswith("{"):
        wrapper = re.search(r'"items"\s*:\s*\[', buffer)
        if not wrapper:
            buffer += text.read(reader.max_record_bytes)
            try:
                yield json.loads(buffer)
            except (ValueError, RecursionError) as exc:
                raise FatalImportError(f"not a JSON array, items wrapper or single object: {exc}") from exc
            return
        buffer = buffer[wrapper.end():]
    else:
        raise FatalImportError("JSON file must start with '[' or '{'")

    position = 0
    while True:
        while position < len(buffer) and buffer[position] in " \t\r\n,":
            position += 1
        if position < len(buffer) and buffer[position] == "]":
            return
        try:
            value, position = decoder.raw_decode(buffer, position)
        except (ValueError, RecursionError) as exc:
            rest = buffer[position:]
            if len(rest) > reader.max_record_bytes:
                raise FatalImportError(f"malformed or oversized JSON element: {exc}") from exc
            more = text.read(CHUNK)
            if not more:
                raise FatalImportError(f"JSON array ends unexpectedly: {exc}") from exc
            buffer, position = rest + more, 0
            continue
        yield value if isinstance(value, dict) else RecordError("not_an_object", "element is not an object")
        if position > CHUNK:
            buffer, position = buffer[position:], 0
