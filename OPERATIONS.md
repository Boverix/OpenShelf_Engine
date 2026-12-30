# Operations

**Backup** (safe during an import; writes a consistent snapshot):

```bash
python3 -m openshelf database backup
```

**Restore**: stop OpenShelf processes, then replace the database and remove its
journal files (substitute your backup's file name):

```bash
cp data/backups/openshelf-YYYYMMDD-HHMMSS.db data/openshelf.db && rm -f data/openshelf.db-wal data/openshelf.db-shm
```

**Health**: `database check` runs SQLite integrity, foreign key and search index
checks; `status` shows size, limits and unfinished jobs. Logs are in `logs/`.

**Capacity** (measured): one part of 22,199 recent OpenAlex works took 7.1 KB per
record in the database, so the 130 GB allowance holds roughly 18 million such
records. The full works snapshot is about 465 million: select with `--since`.

**Upgrading**: after updating the code, run `openshelf init` once to migrate the
database (back it up first).

Backups are not rotated; delete old ones yourself. Keep the database on a local
disk, not a network share.
