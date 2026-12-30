"""Streaming XML. Each record element becomes a dict with namespaces removed."""

from xml.etree import ElementTree
from xml.parsers import expat

from .base import FatalImportError

DEFAULT_TAGS = ("record", "entry", "item", "document", "book")


def _local(name):
    return name.rsplit("}", 1)[-1]


def to_value(element, depth=0):
    if depth > 30:
        raise FatalImportError("XML record is nested too deeply")
    result = {f"@{_local(k)}": v for k, v in element.attrib.items()}
    for child in element:
        name, value = _local(child.tag), to_value(child, depth + 1)
        if name not in result:
            result[name] = value
        elif isinstance(result[name], list):
            result[name].append(value)
        else:
            result[name] = [result[name], value]
    text = (element.text or "").strip()
    if not result:
        return text
    if text:
        result["#text"] = text
    return result


class EntityGuard:
    """Reject DTD entity declarations before the tree builder can expand them.

    A second parser reads the same bytes until the root element starts (a DTD
    cannot come later), so every encoding expat understands is covered.
    """

    def __init__(self):
        self.parser = expat.ParserCreate()
        self.parser.EntityDeclHandler = self._declared
        self.parser.StartElementHandler = self._started
        self.done = False

    def _declared(self, *_):
        raise FatalImportError("XML entity declarations are not accepted")

    def _started(self, *_):
        self.done = True

    def feed(self, data):
        if self.done:
            return
        try:
            self.parser.Parse(data, not data)
        except expat.ExpatError:
            self.done = True  # the tree builder reports the damage


class _Guarded:
    """The stream as ElementTree sees it: no entities, no unbounded record."""

    def __init__(self, stream, limit):
        self.stream = stream
        self.limit = limit
        self.entities = EntityGuard()
        self.pending = 0  # bytes read since the last record was released

    def read(self, size=-1):
        data = self.stream.read(size)
        self.entities.feed(data)
        self.pending += len(data)
        if self.pending > self.limit + (1 << 16):  # one read block of tolerance
            raise FatalImportError(f"XML record exceeds {self.limit} bytes")
        return data


def records(stream, reader):
    tags = set(reader.record_tags or DEFAULT_TAGS)
    stack, inside = [], 0
    source = _Guarded(stream, reader.max_record_bytes)
    try:
        for event, element in ElementTree.iterparse(source, events=("start", "end")):
            is_record = _local(element.tag) in tags
            if event == "start":
                stack.append(element)
                inside += is_record
                continue
            stack.pop()
            inside -= is_record
            if inside == 0 and (is_record or len(stack) == 1):
                source.pending = 0
                if is_record:
                    value = to_value(element)
                    yield value if isinstance(value, dict) else {"#text": value}
                if stack:  # free what has been read
                    stack[-1].remove(element)
    except ElementTree.ParseError as exc:
        raise FatalImportError(f"XML is damaged: {exc}") from exc
