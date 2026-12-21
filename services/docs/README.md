# codeintel-docs

Grounded Docs 3.7.0 (`--read-only` MCP, full-text search, no embeddings, no cloud keys). `index.sh` indexes
the shared libraries of `docs/libraries.txt` (private overlay; exact versions of your lock files) and each
registry project's documents as `<project>-docs` from `git archive` of `docs.paths` on the project branch;
it removes versions no longer listed. `FORCE=1 ./index.sh` re-indexes everything; `DOCS_REF=<ref>` indexes
project documents from another ref.

Since 3.7.0 a `--read-only` server opens the store read-only and refuses to start while a store migration is
pending (it checks, never applies). `<core>/up.sh docs` therefore stops the old server and applies pending
migrations once with the image of `compose.yaml` (`list`, no network) before starting it; on a migrated store
that step changes nothing. `index.sh` writes through the CLI (`docker exec … scrape/remove`), which is not
read-only, next to the running server.
