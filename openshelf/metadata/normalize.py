"""Text normalization shared by adapters, deduplication and search."""

import html
import re
import unicodedata

LANGUAGES = {
    "english": "en", "eng": "en", "italian": "it", "ita": "it", "french": "fr", "fre": "fr",
    "fra": "fr", "german": "de", "ger": "de", "deu": "de", "spanish": "es", "spa": "es",
    "russian": "ru", "rus": "ru", "chinese": "zh", "chi": "zh", "zho": "zh", "portuguese": "pt",
    "por": "pt", "japanese": "ja", "jpn": "ja", "latin": "la", "lat": "la", "dutch": "nl",
    "dut": "nl", "nld": "nl", "polish": "pl", "pol": "pl",
}


def clean(value):
    """Collapse whitespace and control characters; empty becomes None."""
    if value is None or isinstance(value, (dict, list)):
        return None
    text = "".join(c if c.isprintable() else " " for c in str(value))
    return " ".join(text.split()) or None


def strip_markup(value):
    if not value:
        return None
    return clean(html.unescape(re.sub(r"<[^<>]*>", " ", str(value))))


def key(value):
    """Case-, accent- and punctuation-insensitive form used for matching."""
    decomposed = unicodedata.normalize("NFKD", str(value or "")).casefold()
    kept = (c if c.isalnum() else " " for c in decomposed if not unicodedata.combining(c))
    return " ".join("".join(kept).split())


def year(value):
    match = re.search(r"(?<!\d)(1[0-9]{3}|20[0-9]{2})(?!\d)", str(value or ""))
    return int(match.group(1)) if match else None


def language(value):
    text = clean(value)
    if not text:
        return None
    text = re.split(r"[;,|]", text.lower())[0].strip()
    return LANGUAGES.get(text, text.split("-")[0] if re.match(r"^[a-z]{2}-", text) else text)


def display_name(name):
    """'Family, Given' becomes 'Given Family'."""
    name = clean(name)
    if name and name.count(",") == 1:
        family, given = (p.strip() for p in name.split(","))
        if family and given:
            return f"{given} {family}"
    return name


def surname(name):
    parts = key(name).split()
    return parts[-1] if parts else ""
