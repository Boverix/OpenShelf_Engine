import csv
import io

from .base import FatalImportError, RecordError


def delimited(stream, reader, **options):
    csv.field_size_limit(reader.max_record_bytes)
    with io.TextIOWrapper(stream, encoding="utf-8-sig", errors="replace", newline="") as text:
        yield from _rows(text, options)


def _rows(text, options):
    rows = csv.DictReader(text, **options)
    while True:
        try:
            row = next(rows)
        except StopIteration:
            return
        except csv.Error as exc:
            # The parser cannot tell where the next record starts.
            raise FatalImportError(f"line {rows.line_num}: {exc}") from exc
        if None in row:
            yield RecordError("extra_columns", f"line {rows.line_num} has more fields than the header")
        elif None in row.values():
            yield RecordError("missing_columns", f"line {rows.line_num} has fewer fields than the header")
        else:
            yield row


def records(stream, reader):
    return delimited(stream, reader)
