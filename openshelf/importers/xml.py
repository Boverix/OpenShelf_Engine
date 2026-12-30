"""Streaming XML. Each record element becomes a dict with namespaces removed."""

from xml.etree import ElementTree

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


class _NoEntities:
    """Reject DTD entity declarations before expat can expand them."""

    def __init__(self, stream):
        self.stream = stream
        self.tail = b""

    def read(self, size=-1):
        data = self.stream.read(size)
        if b"<!ENTITY" in self.tail + data:
            raise FatalImportError("XML entity declarations are not accepted")
        self.tail = data[-8:]
        return data


def records(stream, reader):
    tags = set(reader.record_tags or DEFAULT_TAGS)
    stack, inside = [], 0
    try:
        for event, element in ElementTree.iterparse(_NoEntities(stream), events=("start", "end")):
            is_record = _local(element.tag) in tags
            if event == "start":
                stack.append(element)
                inside += is_record
                continue
            stack.pop()
            inside -= is_record
            if inside == 0 and (is_record or len(stack) == 1):
                if is_record:
                    value = to_value(element)
                    yield value if isinstance(value, dict) else {"#text": value}
                if stack:  # free what has been read
                    stack[-1].remove(element)
    except ElementTree.ParseError as exc:
        raise FatalImportError(f"XML is damaged: {exc}") from exc
