"""Where a work can be found: legitimate sources only.

Links come from public identifiers and from the official-source adapters that
set them. Locations found in operator-supplied exports are never turned into
links.
"""

import json
from urllib.parse import quote, urlsplit

FREE = {"arxiv": "https://arxiv.org/abs/{}", "iacr": "https://eprint.iacr.org/{}",
        "gutenberg": "https://www.gutenberg.org/ebooks/{}"}
ORDER = {"free": 0, "borrow": 1, "info": 2}
MAX_LINKS = 6


def where_to_find(conn, document_id):
    """Return [{'url', 'access': 'free' | 'borrow' | 'info'}], best access first."""
    found = {}

    def add(url, access):
        if urlsplit(url).scheme in ("http", "https") and ORDER[access] < ORDER.get(found.get(url), 9):
            found[url] = access

    identifiers = conn.execute(
        "SELECT DISTINCT scheme, value FROM identifiers WHERE document_id = ? "
        "AND scheme IN ('arxiv','iacr','gutenberg','doi','isbn13') ORDER BY scheme, value",
        (document_id,)).fetchall()
    isbn = None
    for scheme, value in identifiers:
        if scheme in FREE:
            add(FREE[scheme].format(quote(value, safe="/.")), "free")
        elif scheme == "doi":
            add("https://doi.org/" + quote(value, safe="/.:-_();"), "info")
        elif isbn is None:
            isbn = value
    # OpenAlex links are addresses found in the data, so they count only when
    # OpenShelf fetched that data itself. Open Library links are built from the
    # work number (or checked, for a friend's record) and always point there.
    rows = conn.execute(
        "SELECT r.normalized FROM source_records r LEFT JOIN datasets d ON d.id = r.dataset_id "
        "WHERE r.document_id = ? AND (r.source_id = 'openlibrary' OR (r.source_id = 'openalex' AND d.fetched = 1))",
        (document_id,))
    for row in rows:
        for link in json.loads(row[0]).get("links", ()):
            add(link["url"], link["access"])
    if isbn and not any("openlibrary.org" in url for url in found):
        add(f"https://openlibrary.org/isbn/{isbn}", "info")
    ranked = sorted(found.items(), key=lambda item: ORDER[item[1]])
    return [{"url": url, "access": access} for url, access in ranked[:MAX_LINKS]]
