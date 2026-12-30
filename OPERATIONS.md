# Operations

## Services (after `deploy/install.sh`)

| Unit | Does |
|---|---|
| openshelf-api | web interface and API |
| openshelf-feed | serves your signed feed to friends |
| openshelf-sync.timer | daily publish and sync |
| openshelf-telegram | the bot; enable it yourself ([TELEGRAM](TELEGRAM.md)) |
| openshelf-resume | at boot, restarts jobs stopped by a shutdown or crash (not ones you paused) |
| openshelf-backup.timer | daily backup, keeps 7 |
| openshelf-check.timer | weekly integrity check |
| openshelf-monitor.timer | hourly; fails below the disk reserve or near the database limit |

```bash
systemctl --failed
```

```bash
journalctl -u openshelf-backup -u openshelf-check -u openshelf-monitor
```

Run commands by hand as the service user:

```bash
cd /var/lib/openshelf && sudo -u openshelf env PYTHONPATH=/opt/openshelf python3 -m openshelf status
```

Backups stay on the same disk. Copy them elsewhere to survive a disk failure.

**Backup** (safe during an import; writes a consistent snapshot):

```bash
python3 -m openshelf database backup
```

**Restore**: stop the services, restore the dump into the database, start again
(substitute your backup's file name):

```bash
sudo systemctl stop openshelf-api openshelf-feed openshelf-sync.timer
```

```bash
sudo -u openshelf pg_restore --exit-on-error --clean --if-exists -d openshelf /var/lib/openshelf/data/backups/openshelf-YYYYMMDD-HHMMSS.dump
```

```bash
sudo systemctl start openshelf-api openshelf-feed openshelf-sync.timer
```

A backup holds the database only. Copy `data/p2p/key.pem` somewhere safe: it is
your identity to friends.

**Health**: `database check` reads every table and looks for unusable indexes and
orphaned documents; `status` shows size, limits and unfinished jobs.

**Capacity** (measured): 22,199 recent OpenAlex works took 8.7 KB per record in
PostgreSQL, so the 130 GB allowance holds roughly 15 million such records. The
full works snapshot is about 465 million: select with `--since`.

**Moving from SQLite** (versions before PostgreSQL): install, then copy the old
records. It can be repeated safely. Merge and reject decisions are not copied.

```bash
python3 -m openshelf database import-sqlite /path/to/openshelf.db
```

**Upgrading**: back up, update the code, then run `openshelf init` once.

`--keep N` removes older automatically named backups.
