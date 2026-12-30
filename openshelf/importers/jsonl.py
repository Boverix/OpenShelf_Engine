import json

from .base import RecordError


def records(stream, reader):
    limit = reader.max_record_bytes
    first = True
    while True:
        line = stream.readline(limit + 1)
        if not line:
            return
        if len(line) > limit and not line.endswith(b"\n"):
            while line and not line.endswith(b"\n"):
                line = stream.readline(limit)
            yield RecordError("too_large", f"line exceeds {limit} bytes")
            continue
        if first:
            line = line.removeprefix(b"\xef\xbb\xbf")
            first = False
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except (ValueError, RecursionError) as exc:
            yield RecordError("invalid_json", str(exc))
            continue
        yield value if isinstance(value, dict) else RecordError("not_an_object", "record is not an object")
