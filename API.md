# REST API

```bash
python3 -m openshelf api serve
```

```bash
python3 -m openshelf api token
```

The web interface is served at `/`; it asks for the token, keeps it for the
browser tab only, and uses the endpoints below.

Listens on `127.0.0.1:8750` (`api.host`, `api.port`). Every endpoint except
`/health` needs `Authorization: Bearer <token>`. The token comes from
`OPENSHELF_API_TOKEN`, else `api.token_file`, created on first start with owner
only permissions. All access is administrative; there are no user roles.

The server speaks plain HTTP. From another machine use an SSH tunnel or a TLS
reverse proxy. A non-loopback address is refused without `--allow-remote`.

```bash
curl -H "Authorization: Bearer $(python3 -m openshelf api token)" "http://127.0.0.1:8750/search?q=distributed+systems"
```

| Method | Path | Body or parameters |
|---|---|---|
| GET | `/health`, `/status` | |
| GET | `/catalogs`, `/catalogs/{source}` | |
| POST | `/catalogs` | `source`, `file` (inside the archive directory), optional `name`, `version`, `format`, `sha256` |
| POST | `/catalogs/{source}/fetch` | `since`, `until`, `set`, `filter`, `max_files`, `import` |
| POST | `/catalogs/{source}/import` | optional `dataset` |
| GET | `/jobs`, `/jobs/{id}` | `limit`; poll every 2-5 s |
| GET | `/jobs/{id}/errors` | `limit`, `offset` |
| POST | `/jobs/{id}/pause`, `/resume`, `/cancel` | |
| GET | `/search` | `q`, `title`, `author`, `publisher`, `doi`, `isbn`, `arxiv`, `language`, `type`, `source`, `year`, `year_from`, `year_to`, `limit` (max 100), `offset` |
| GET | `/documents/{id}` | |
| GET | `/duplicates` | `limit` |
| POST | `/duplicates/{id}/merge`, `/reject` | |
| POST | `/database/backup`, `/database/check` | answer `202` with a job |
| GET | `/peers`, `/quarantine` | friends are added on the command line only |
| POST | `/peers/{id}/sync`, `/block`, `/unblock`; `/publish` | |
| POST | `/quarantine/{id}/accept`, `/reject`; `/documents/{id}/report` | |

Search results and documents include `links`: `[{"url", "access"}]`.

Request bodies are JSON (`Content-Type: application/json`, up to 64 KiB).
Errors are `{"error": "..."}` with 400, 401, 403, 404, 405, 409, 413, 415 or 500.

Fetch, import and resume answer `202` at once and run in separate processes,
which keep running if the API stops; their output is in `logs/jobs.log`.
`POST /catalogs` and `/search` answer only when done (hashing a large file or a
broad search can take a while), without blocking other requests.

Differences from the specification: there is no `/downloads`, because OpenShelf
never downloads documents, and fetching an arbitrary URL (the `custom` source) is
available from the command line only.
