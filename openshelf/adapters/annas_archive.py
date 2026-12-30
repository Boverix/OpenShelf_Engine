"""Anna's Archive torrent metadata feed adapter.

The feed contains metadata only. OpenShelf fetches the JSON dataset when the
operator supplies its HTTPS URL; it never follows magnet links or downloads
torrent payloads.
"""

import base64
import re
from urllib.parse import parse_qs, urlsplit

from .base import Adapter, register
from ..metadata import normalize


_BTIH = re.compile(r"^(?:[0-9a-f]{40}|[a-z2-7]{32})$", re.I)


def _btih(value):
    value = normalize.clean(value)
    if not value:
        return None
    value = re.sub(r"^urn:btih:", "", value, flags=re.I).strip().lower()
    if not _BTIH.fullmatch(value):
        raise ValueError("btih must be a 40-character hexadecimal or 32-character base32 hash")
    # Canonicalize both BitTorrent v1 encodings to hexadecimal so the same
    # info-hash cannot bypass source-level deduplication via base32 notation.
    if len(value) == 32:
        value = base64.b32decode(value.upper()).hex()
    return value


def _btih_from_magnet(magnet):
    if not magnet:
        return None
    for value in parse_qs(urlsplit(magnet).query).get("xt", []):
        if value.lower().startswith("urn:btih:"):
            return _btih(value)
    return None


@register
class AnnasArchiveAdapter(Adapter):
    source_id = "annas-archive"
    display_name = "Anna's Archive"
    description = "Torrent metadata feed (metadata only; no torrent payload downloads)"
    url = "https://annas-archive.gl"
    formats = ("json",)
    update_frequency = "manual"
    usage_notes = "Supply an HTTPS feed URL or Wayback snapshot you are authorized to access."
    fetch_kind = "annas_archive"
    fetch_hosts = ("annas-archive.gl", "web.archive.org")

    def normalize(self, raw):
        if not isinstance(raw, dict):
            raise ValueError("torrent metadata record must be an object")

        metadata = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        title = raw.get("display_name") or metadata.get("title") or raw.get("title")
        magnet = normalize.clean(raw.get("magnet_link"))
        btih = _btih(raw.get("btih")) if raw.get("btih") else _btih_from_magnet(magnet)
        external_id = btih or raw.get("aacid") or raw.get("url")

        return self.build(
            raw,
            external_id=external_id,
            title=title,
            ids=[("btih", btih)] if btih else [],
            location=normalize.clean(raw.get("url")),
            magnet_link=magnet,
        )
