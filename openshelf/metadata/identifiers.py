"""Identifier normalization. Invalid values become None and are never matched."""

import re

_DOI = re.compile(r"^10\.\d{4,9}/\S+$")
_ARXIV = re.compile(r"^(\d{4}\.\d{4,5}|[a-z\-]+(\.[a-z]{2})?/\d{7})(v\d+)?$", re.I)
_ORCID = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]")


def doi(value):
    if not value:
        return None
    text = str(value).strip()
    text = re.sub(r"^(doi:\s*|https?://(dx\.)?doi\.org/)", "", text, flags=re.I)
    text = text.strip().rstrip(".,;").lower()
    return text if _DOI.match(text) else None


def _isbn10_ok(s):
    return sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(s)) % 11 == 0


def _isbn13_ok(s):
    return sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(s)) % 10 == 0


def isbn13(value):
    """Validate an ISBN-10 or ISBN-13 and return the ISBN-13 form."""
    text = re.sub(r"[\s\-]", "", str(value or "")).upper()
    if re.fullmatch(r"\d{9}[\dX]", text) and _isbn10_ok(text):
        core = "978" + text[:9]
        check = (10 - sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(core)) % 10) % 10
        return core + str(check)
    if re.fullmatch(r"97[89]\d{10}", text) and _isbn13_ok(text):
        return text
    return None


def arxiv(value):
    text = re.sub(r"^(arxiv:|oai:arxiv\.org:|https?://arxiv\.org/abs/)", "", str(value or "").strip(), flags=re.I)
    match = _ARXIV.match(text)
    return match.group(1).lower() if match else None


def orcid(value):
    match = _ORCID.search(str(value or "").upper())
    return match.group(0) if match else ""


def hexhash(value, length):
    text = str(value or "").strip().lower()
    return text if re.fullmatch(rf"[0-9a-f]{{{length}}}", text) else None
