# Configuration

Read from `--config`, else `$OPENSHELF_CONFIG`, else `./config.yaml`, else
built-in defaults. Relative paths are relative to the file's directory. Unknown
keys and invalid values are refused at startup.

The file is a YAML subset (nested mappings of scalars, comments); lists and other
YAML features are not supported, which avoids a third-party parser.

| Key | Default | Meaning |
|---|---|---|
| database.url | dbname=openshelf | libpq connection string (or `OPENSHELF_DATABASE_URL`); keep passwords in `~/.pgpass`, not here |
| database.schema | openshelf | schema holding the tables |
| database.path | data/openshelf.db | lock files live beside it |
| telegram.token_file | data/telegram.token | bot token (or `OPENSHELF_TELEGRAM_TOKEN`) |
| telegram.allowed_chats | empty | comma separated chat numbers the bot answers |
| p2p.dir | data/p2p | signing key, feed, mirrors |
| p2p.host / p2p.port | 127.0.0.1 / 8751 | feed server address |
| p2p.max_records_per_sync | 100000 | per friend |
| p2p.probation_records | 1000 | accepted records before the full quota |
| p2p.flag_quorum | 2 | friends needed to drop a record |
| p2p.mirror | true | re-serve friends' signed feeds |
| p2p.blocked_words | empty | comma separated |
| imports.batch_size | 500 | records per transaction (max `max_batch_size`, 5000) |
| imports.checkpoint_interval | 500 | upper bound on records between checkpoints |
| imports.resume_enabled | true | continue from checkpoints |
| imports.max_error_ratio | 0.5 | pause when exceeded |
| imports.error_check_min_records | 200 | before the ratio is evaluated |
| imports.max_logged_errors | 10000 | per job; all errors are still counted |
| imports.max_record_mb | 8 | per record |
| storage.reserve_gb | 20 | free space that must remain |
| storage.max_database_gb | 130 | imports wait above this |
| fetch.max_file_gb | 20 | largest single download |
| fetch.timeout_seconds / retries | 120 / 5 | network patience, with backoff |
| fetch.request_delay_seconds | 3 | pause between API pages |
| fetch.contact | empty | address added to the User-Agent; sent to catalog servers only if you set it |
| storage.max_archives_gb | 250 | fetches wait above this |
| api.host / api.port | 127.0.0.1 / 8750 | API address |
| api.token_file | data/api.token | access token (or `OPENSHELF_API_TOKEN`) |
| progress.update_interval_seconds | 3 | progress refresh |
| logging.level / directory | INFO / logs | rotating log file |

`database.journal_mode`, `database.cache_size_mb`, `downloads.*`, `storage.document_dir`, `temporary_dir` and
`progress.detailed_logging` are accepted but not used by any operation yet.
