Runners of the rules service live here, one per project: `<project>.sh`. A runner runs the project's checks
(e.g. `make -f <core>/codeintel.mk CI_REPORTS=<dir> codeintel-guards`) and sends each report with
`<core>/bin/rules-report.sh <project> <suite> <file> --format <format>`. `<core>/services/rules/runner.sh
<project>` and `discover.sh --with-guards` call it.
