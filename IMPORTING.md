# Importing

## Fetching

`catalog fetch` is a job like an import: progress, Ctrl-C or `catalog pause`,
and `catalog resume`. Downloads resume with HTTP Range when the server confirms
the file is unchanged; harvests resume from the last saved page. If a server has
expired the continuation token, resume once more to restart that harvest.
Unfinished data stays in `.part` files under `archives/<source>/` and is never
registered. Fetched files are registered automatically; `--import` imports them.

## Import

`catalog register` hashes the file and records the dataset. `catalog import`
re-verifies the hash, streams records, and commits in batches.

* **Progress** is shown live and stored in the job (`jobs status N`). The
  percentage and estimate are by input bytes; record totals are unknown until
  the end.
* **Pause**: Ctrl-C, SIGTERM, or `catalog pause N` from another terminal.
* **Resume**: `catalog resume N`. The file is re-read and already committed
  records are skipped, which is safe for compressed input.
* **Crash or reboot**: the job shows `PAUSED` at the next command; resume it.
* **Bad records** are logged (`jobs errors N`) and skipped.
* **Too many bad records** pauses the job. **A damaged stream** fails it.
  **Disk limits** set `WAITING_FOR_RESOURCE`.
* A second import started meanwhile waits as `QUEUED`.

Parquet is not supported.
