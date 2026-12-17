"""Build-time warm-up for the Serena image.

Starts each language server Serena 2.1.0 manages itself once, on a throw-away sample project,
so that pyright (installed via uvx) and typescript + typescript-language-server (installed via
npm into $SERENA_HOME) are fetched at build time, at the exact versions serena-agent pins,
instead of being downloaded on first use at serve time. gopls is a binary in the image already.
Exits non-zero if any of the three languages yields no symbols.
"""
import os
import subprocess
import sys

from serena.agent import SerenaAgent
from serena.config.serena_config import SerenaConfig
from serena.repl.api.lsp_api import LspApi

ROOT = "/tmp/prewarm/sample"
FILES = {
    "a.py": "def hello_py() -> int:\n    return 1\n",
    "b.ts": "export function helloTs(): number {\n  return 1;\n}\n",
    "tsconfig.json": '{"compilerOptions": {"strict": true}}\n',
    "go.mod": "module sample\n\ngo 1.27.0\n",
    "c.go": "package sample\n\nfunc HelloGo() int { return 1 }\n",
}

os.makedirs(ROOT, exist_ok=True)
for name, body in FILES.items():
    with open(os.path.join(ROOT, name), "w") as fh:
        fh.write(body)
subprocess.run(["git", "init", "-q", ROOT], check=True)

meta = "/data/projects/sample/.serena"
os.makedirs(meta, exist_ok=True)
with open(os.path.join(meta, "project.yml"), "w") as fh:
    fh.write('project_name: "prewarm"\nlanguage_servers: ["python", "go", "typescript"]\n')

config = SerenaConfig.from_config_file().with_headless_mode_overrides()
agent = SerenaAgent(project=ROOT, serena_config=config)
api = LspApi(agent)
failed = []
for rel in ("a.py", "b.ts", "c.go"):
    overview = agent.execute_task(lambda rel=rel: api.get_symbols_overview(rel))
    names = [s.name for s in overview.symbols]
    print(f"prewarm {rel}: {names}", flush=True)
    if not names:
        failed.append(rel)
agent.on_shutdown()
sys.exit(1 if failed else 0)
