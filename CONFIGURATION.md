# Configuration

Read from `--config`, else `$OPENSHELF_CONFIG`, else `./config.yaml`, else
built-in defaults. Relative paths are relative to the file's directory. Unknown
keys and invalid values are refused at startup.

The file is a YAML subset (nested mappings of scalars, comments); lists and other
YAML features are not supported, which avoids a third-party parser.

| Key | Default | Meaning |
|---|---|---|
| database.path | data/openshelf.db | database file |
| database.cache_size_mb | 64 | SQLite page cache |
| imports.batch_size | 500 | records per transaction (max `max_batch_size`, 5000) |
| imports.checkpoint_interval | 500 | upper bound on records between checkpoints |
| imports.resume_enabled | true | continue from checkpoints |
| imports.max_error_ratio | 0.5 | pause when exceeded |
| imports.error_check_min_records | 200 | before the ratio is evaluated |
| imports.max_logged_errors | 10000 | per job; all errors are still counted |
| imports.max_record_mb | 8 | per record |
| storage.reserve_gb | 20 | free space that must remain |
| storage.max_database_gb | 130 | imports wait above this |
| progress.update_interval_seconds | 3 | progress refresh |
| logging.level / directory | INFO / logs | rotating log file |

`downloads.*`, `storage.document_dir`, `temporary_dir`, `max_archives_gb` and
`progress.detailed_logging` are accepted but not used by any operation yet
(`max_archives_gb` is only shown by `status`).
