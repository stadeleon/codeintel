# codeintel-docs

Grounded Docs 3.4.1 (`--read-only` MCP, full-text search, no embeddings, no cloud keys). `index.sh` indexes
the shared libraries of `docs/libraries.txt` (private overlay; exact versions of your lock files) and each
registry project's documents as `<project>-docs` from `git archive` of `docs.paths` on the project branch;
it removes versions no longer listed. `FORCE=1 ./index.sh` re-indexes everything; `DOCS_REF=<ref>` indexes
project documents from another ref.
