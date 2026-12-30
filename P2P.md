# Sharing with trusted friends

Each node publishes a signed feed of the metadata it fetched itself, and pulls
the feeds of friends whose keys you added by hand. Every node keeps its own
PostgreSQL database, so searches never leave your machine.

## Set up

1. Put both machines on a private network (for example WireGuard or Tailscale)
   and set `p2p.host` in `config.yaml` to your address on it. The feed server is
   read only and separate from the admin API, which stays on loopback.
2. Serve your feed (the `openshelf-feed` service does this) and publish:

```bash
openshelf peer serve
```

```bash
openshelf peer publish
```

3. Exchange public keys over a channel you trust. Print yours:

```bash
openshelf peer key
```

4. Add your friend and pull:

```bash
openshelf peer add bob http://100.64.0.2:8751 THEIR_KEY
```

```bash
openshelf peer sync
```

`openshelf-sync.timer` publishes and syncs daily.

## What is shared

Bibliographic records from arXiv, IACR, Gutenberg, Crossref, OpenAlex and Open
Library that you fetched or imported yourself. Never shared: documents, file
information, locations, `custom` or other operator-supplied catalogs, and
abstracts except from arXiv and OpenAlex. Records received from friends are not
republished as yours.

An official source's importer trusts the file you give it: do not register a
third-party export as `crossref` or similar if you would not pass it on.

## Feed

`feed.json` holds a manifest and its Ed25519 signature; `segments/NNNNNN.jsonl.gz`
hold `put`, `del` and `flag` operations. Segments are only ever appended, and each
is checked against the signed size and SHA-256. A feed with fewer segments than
already applied is refused. With `p2p.mirror`, a friend's signed feed is also
served at `/mirrors/<fingerprint>/`, so a third friend can get it from you while
still verifying the original key.

## Spam control

* Only known sources; lengths, years, identifiers and control characters are
  checked; web addresses in titles, authors or publishers are rejected.
* Links are never taken from friends, except Open Library's own pages.
* The same title, authors and year more than 20 times in a segment is a flood.
* `p2p.blocked_words` rejects names containing your words.
* A DOI you hold first hand under an unrelated title is held for review.
* Segment size, records per segment and records per sync are limited. Until
  1,000 records are accepted, a friend gets 10,000 per sync.

## Reputation

    score = (accepted + 500) / (accepted + 500 + 10 * (rejected + 25 * reports))

| Score | Standing | Effect |
|---|---|---|
| 0.9 or more | trusted | records are imported; their flags count |
| 0.6 to 0.9 | review | new records wait in quarantine |
| below 0.6 | blocked | nothing is synced until `peer unblock` |

A segment is judged, with its own bad records counted, before any of it is
stored. For a new friend one report means review and two mean blocked.

* `openshelf peer report DOCUMENT_ID` (or the button in the web interface)
  removes what friends supplied for that document, keeps it out, counts against
  the sender and publishes your flag.
* A record flagged by `p2p.flag_quorum` (2) trusted friends is removed, even if
  someone else sent it. Your own records are never removed by friends.
* Your own copy always wins. Between friends, the higher `--priority` wins.
* `peer remove` deletes the friend, everything they supplied and your mirror of
  their feed. A blocked friend's mirror is not served.

Reputation is local: scores are not exchanged, only flags.

## Limits

* A friend's flag quorum needs at least two other friends.
* A node that loses its database or `data/p2p` must tell friends to remove and
  add it again.
* Duplicate-merge decisions are not shared yet.
* Tested with two to four nodes on one machine, not across a real network.
