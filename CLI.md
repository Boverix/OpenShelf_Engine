# Command line

Global option: `--config FILE` (before the command).

```
init                                   status [--check]
catalog list | manifest | inspect SOURCE [FILE]
catalog discover SOURCE NAME [--version V --url U --estimated-bytes N --status S]
catalog register SOURCE FILE [--name N --version V --format F --sha256 H]
catalog import SOURCE [--dataset ID]
catalog fetch SOURCE [--since D|last --until D --set S --filter F --max-files N --url U --import]
catalog pause|resume|cancel JOB_ID     catalog verify SOURCE
search [TEXT] [--title --author --publisher --doi --isbn --arxiv --language
               --type --source --year --year-from --year-to --limit --offset --json]
show DOCUMENT_ID
jobs list | status JOB_ID | errors JOB_ID | run JOB_ID | resume-interrupted
duplicates list | merge ID | reject ID
telegram
database check | backup [DESTINATION] [--keep N] | import-sqlite PATH
peer key | list | publish | serve [--host --port]
peer add NAME URL KEY [--priority N] | sync [NAME] | block|unblock|remove NAME
peer report DOCUMENT_ID | quarantine [accept|reject ID]
api serve [--host H --port P --allow-remote] | api token
```

Text search matches word prefixes and requires every word. Exit codes: 0
success, 1 job or check did not succeed, 2 usage or operational error.
