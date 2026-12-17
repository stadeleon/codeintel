# codeintel-worklog

Work log with real intervals per ticket (`work_start`, `work_stop`, `work_add`, `work_list`,
`buffer_summary`), optional Jira sync and scheduling of buffered rows into worklogs (`log_preview`,
`log_commit` — the latter only on the owner's word), day closing and stand-up drafts for projects with
`day_close`. Projects: `worklog/projects.yaml` of the private overlay; credentials:
`secrets/<file>` (git-ignored) or `jira.repo_env`. `up.sh` builds and (re)creates the service; tests:
`./run-tests.sh`.
