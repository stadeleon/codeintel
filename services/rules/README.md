# codeintel-rules

Architecture rules catalogue (a directory you own, `rules.yaml` `catalogue.path`), per-project settings
(architecture type, approaches, strictness, exceptions — changed only with the owner key on the page) and
check results by severity. MCP: `rules_for`, `findings`, `run_compare`, `run_submit`, `rule_get`,
`catalogue_info`, `project_list`, `project_show`, discovery. Reports arrive through `bin/rules-report.sh`
from project runners (`services/rules/runner.sh <project>`, private overlay `rules/runners/`); raw formats:
import-linter text, SARIF, dependency-cruiser JSON, JUnit, go test JSON, canonical JSON. `discover.sh`
proposes settings from a commit. Tests: `./run-tests.sh`.
