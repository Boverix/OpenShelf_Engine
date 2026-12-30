"""Sharing metadata records among a few trusted friends.

Each node publishes a signed feed of the records it fetched itself and pulls the
feeds of friends whose keys its operator added by hand. Documents, file
locations and operator-supplied exports are never shared.
"""

# Sources fetched from their official services. Nothing else is published or
# accepted from a friend.
SHAREABLE = ("arxiv", "iacr", "gutenberg", "crossref", "openalex", "openlibrary")

# Metadata licences that clearly allow passing abstracts on.
SHARE_ABSTRACTS = ("arxiv", "openalex")

MAX_SEGMENT_RECORDS = 10000
MAX_SEGMENT_BYTES = 64 * 1024 * 1024       # compressed
MAX_SEGMENT_PLAIN = 128 * 1024 * 1024      # decompressed
MAX_FEED_BYTES = 8 * 1024 * 1024
