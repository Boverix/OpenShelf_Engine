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

Backups are not rotated; delete old ones yourself. Keep the database on a local
disk, not a network share.
