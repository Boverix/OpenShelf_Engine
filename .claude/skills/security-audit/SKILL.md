---
name: security-audit
description: Audit the whole OpenShelf codebase and deployment for security problems. Unlike a diff review, it covers everything.
---

# Security audit

Trace untrusted data to where it acts. Untrusted: catalog files and fetched
records, friends' feeds, HTTP requests to the API and feed server, Telegram
messages, file names and configuration values that reach a shell, SQL or a path.

* **Surfaces**: `api/server.py`, `p2p/server.py`, `p2p/sync.py`, `telegram.py`,
  `catalog/downloader.py`, `importers/`, `web/app.js`.
* **Injection**: SQL built with f-strings, `to_tsquery` input, subprocess arguments,
  HTML sinks, terminal escapes, log lines, spreadsheet-like output.
* **Paths**: traversal and symlinks in register, mirror, backup and static serving.
* **Network**: SSRF and redirects, TLS, size and time limits, slow clients,
  decompression and parser bombs (XML, JSON depth).
* **Access**: authentication on every admin route, token storage and comparison,
  CSRF, bind addresses, Telegram allow list.
* **Peers**: signature and hash checked before parsing, rollback and replay, what
  one hostile friend can delete, hide, poison or exhaust; what gets published.
* **Deployment**: `deploy/` runs as root or the service user; file permissions,
  unit hardening, database role rights, secrets in process lists and backups.
* **Dependencies and repository**: no secrets committed; `psycopg` only.

Project rules to enforce: never download documents; never turn URLs from
operator-supplied exports into links.
