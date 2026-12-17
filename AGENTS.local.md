# AGENTS.local.md — загальний шар «Код-інтелект» (оверлей, не в git репозиторіїв)

Доповнює `CLAUDE.md`/`AGENTS.md` проєкту й має пріоритет там, де вони про одне.
Живе в ядрі codeintel (`$CODEINTEL_DIR`); шар інсталяції може перевизначити його файлом AGENTS.local.md приватного оверлею. У корені репозиторію проєкту — лише посилання
`AGENTS.local.md` і `CLAUDE.local.md` (обидва в `.gitignore`). Процес окремого проєкту — його власний шар
`projects/<проєкт>/AGENTS.local.md` (у приватному оверлеї; посилання проєкту ведуть на згенерований файл).
Немає оверлею — цього шару немає, і жодна перевірка нижче ні від кого не вимагається.

## MCP-сервери (локальний scope клієнта, через dev-proxy за hostname)

| сервер MCP | адреса | для чого |
|---|---|---|
| `codeintel-graph` | `http://graph.codeintel.localhost/mcp` | граф зв'язків із SCIP-індексу гілки проєкту (`branch` у реєстрі): `who_calls`, `callees`, `find_symbol`, `file_outline`, `cypher`, `graph_info`; вибір тестів: `tests_for_change`, `cleanup_registry_for`; проєкти: `project_list`, `project_show`. **Кожен інструмент вимагає `project`** |
| `codeintel-serena` | `http://serena.codeintel.localhost/mcp` | живі запити мовних серверів по поточному дереву, лише читання: `find_symbol`, `find_referencing_symbols`, `get_symbols_overview` …; проєкт обирається шляхом: `activate_project(<repo_path або дерево wt-*>)` |
| `codeintel-docs` | `http://docs.codeintel.localhost/mcp` | Grounded Docs: документація бібліотек РІВНО версій проєктів (спільні бібліотеки) + документи проєкту бібліотекою `<project>-docs` |
| `context7` | хмара | РЕЗЕРВ документації: лише якщо бібліотеки немає в `codeintel-docs`; у запитах — лише загальні питання, без коду, назв сутностей і назви проєкту |
| `codeintel-worklog` | `http://worklog.codeintel.localhost/mcp` | облік часу: `work_start`, `work_stop`, `work_add`, `work_list`, `buffer_summary`, `log_preview`, `log_commit` (див. «Облік часу») |
| `codeintel-rules` | `http://rules.codeintel.localhost/mcp` | архітектурні правила проєкту й результати їхніх перевірок: `rules_for`, `findings`, `run_compare`, `run_submit`, `rule_get`, `catalogue_info`, `project_list`, `project_show` (див. «Правила»). **Кожен інструмент проєктний — `project` явно** |

Кожен запит до `*.codeintel.localhost` несе заголовок `X-Codeintel-Token` (його прописує
`install.sh`; без нього проксі відповідає 403).

## Проєкти: `project` — ЯВНО в кожному виклику

Усі MCP оверлею працюють з кількома незалежними проєктами; реєстр — `codeintel-projects.yaml` у корені оверлею
(`project_list`, `project_show`). **Типового проєкту немає**, `project_use` теж: сервер один на всіх агентів
одночасно. Ім'я проєкту передає кожен виклик.

- **`codeintel-graph`** — кожен інструмент приймає `project`; без нього — помилка зі списком зареєстрованих
  проєктів, так само для невідомого. Граф, `.scip`, свіжість (`stale`) і вотчер у кожного проєкту свої.
- **`codeintel-docs`** — сторонній сервер без параметра `project`: спільні бібліотеки шукаються за іменем
  (`library="fastapi"`, `version` з lock-файлу), документи проєкту — бібліотекою `<project>-docs`. Які бібліотеки
  й версії в проєкту — `project_show(project=…)` → `docs.libraries`.
- **`codeintel-serena`** — проєкт = шлях: `activate_project(<repo_path>)` або дерево `wt-*`; `repo_path` — у
  `project_show`. Окремого параметра немає й не потрібно.
- **`codeintel-worklog`** — `project` явно (власний `services/worklog/projects.yaml`, ключі ті самі).
- **`codeintel-rules`** — `project` явно в кожному інструменті (ключ реєстру).

Яке ім'я в тебе — з `project_list`; для каталогу — `$CODEINTEL_DIR/bin/projects.sh which <шлях>`.

## Свіжість графа

Граф описує **останній проіндексований коміт гілки проєкту** (`graph_info` показує SHA і `stale`). Для коду,
якого ще немає в цій гілці, — Serena. `stale: true` — граф позаду гілки (`behind_local`, `reason`,
`consecutive_failures`, `last_error`), результати можуть бути неповними (`tests_for_change` тоді починається з
`warning`): дочекайся `stale: false` або `make codeintel-reindex` (де проєкт підключає `codeintel.mk`) / `services/graph/reindex.sh
--project <ім'я>`; якщо `consecutive_failures` росте — це поломка переіндексації, доповідай, а не чекай.
Після зміни гілки граф переіндексовується сам (вотчер оверлею, кожні 5 хв); відставання довше 15 хв або ≥ 2
невдачі поспіль — системне сповіщення macOS. Стан — `.cache/graph-status/<проєкт>/status.json`, `bin/status.sh`.
Виклики між сервісами по HTTP граф не бачить: маршрути шукай текстом.

## Правила (codeintel-rules) — тригери

Сервіс `codeintel-rules` зберігає каталог архітектурних правил, налаштування проєкту (тип архітектури, підходи, суворість,
винятки) і результати перевірок: критичні, зауваження, не зіставлено, поза профілем. Він **нічого не блокує** і **не
дозволяє агентові міняти налаштування**: у MCP такого інструмента немає, а HTTP-запити на зміну налаштувань, винятків, версії каталогу чи видалення результатів приймаються лише від сесії власника (окремий ключ власника, cookie `codeintel_owner`); ключ агента для них дає 403. Виняток дає лише власник на сторінці
`http://rules.codeintel.localhost/`. Якщо інструментів `codeintel-rules` у сесії немає — крок пропускається й
називається у звіті. Усі виклики — з `project="<ключ реєстру>"`.

- **Архітектор і розробник — на старті задачі**, до першого рядка коду: `rules_for(project, paths=[<що зачепиш>])`.
  Дотримуйся чинних правил: критичні обов'язкові, зауваження — або виправ, або обґрунтуй у звіті. Незрозуміле правило —
  `rule_get(id)`, а не здогад. Звіт містить розділ «Правила»: які правила були чинні для твоїх шляхів.
- **`test-engineer` — після зеленого прогону архітектурних тестів**: надішли їхні звіти в сервіс —
  `$CODEINTEL_DIR/services/rules/runner.sh <project> --from-existing <каталог звітів> --commit <SHA> --branch <гілка> --dirty <true|false>` (або з `manifest.json` поруч зі звітами) або повторний прогін
  прогонником (`runners/<project>.sh`, у дерево проєкту пишеться лише git-ігнорований `web/dist`). Число надісланих
  наборів і статуси — у примітці `tests`. Імена файлів у каталозі звітів — ті, що названо в прогоннику проєкту. Для проєкту без прогонника — `run_submit(project, suite, branch, commit,
  dirty, findings)` зі знахідками власних перевірок.
- **`code-reviewer` і тімлід — перед злиттям**: `findings(project, branch=<гілка тікета>, new_only=true)` і
  `run_compare(project, base=<основна гілка проєкту>, head=<гілка тікета>)`. **Нові критичні знахідки названі у звіті**;
  нові не зіставлені (`rule_id = null`) — теж (треба рядок у `mappings/<project>.yaml` оверлею). Нова критична — блокер
  рев'ю, доки її не виправлено або власник не дав виняток на сторінці.
- Токен у виводі, логах і звітах не друкувати; звіти шле `bin/rules-report.sh` (токен лише у файлі заголовків).
- Підключення сервера до нового проєкту й повний опис інструментів — `services/rules/README.md` оверлею.

## Облік часу (worklog) — крок виконавця (рішення замовника 17.11.2026)

Години рядка дорівнюють сумі **реальних** інтервалів, які записує сам виконавець, а не оцінці
й не часу комітів. Сервіс — `codeintel-worklog` (сторінка `http://worklog.codeintel.localhost`,
опис — `services/worklog/README.md` оверлею). Ключі тікетів і процес Jira — у шарі проєкту.

- **Проєкт — завжди явно:** кожен виклик worklog несе `project="<ім'я>"` (сервіс веде кілька незалежних
  проєктів; без параметра береться збережений активний — не покладайся).
- **Початок — до першого коміту:** `work_start(project="<ім'я>", tickets=["<ключ>"], description="…")` → `work_id`.
  Запиши `work_id` у свій звіт: наступний виконавець того ж тікета продовжує його
  `work_start(project="<ім'я>", tickets=[], work_id=<id>)`, а не створює новий рядок.
- **Пауза — `work_stop(project="<ім'я>", work_id=<id>)` на КОЖНІЙ паузі**: рецензія, прогін довше 10 хв, відповідь
  тімліда чи замовника. У проєкті з `day_close` відкритий запис рахується в кожному дні повністю, ліміту немає;
  забутий запис виправляє `work_stop(…, end="<місцевий час>")`, а якщо день уже закрито — `day_reopen` → `work_stop(end=…)` →
  `day_close`. Повернувся до роботи — `work_start(project="<ім'я>", tickets=[], work_id=<id>)`.
- **Після мержу — останній `work_stop(project="<ім'я>", work_id=<id>, description="…")`** з описом для
  worklog **мовою проєкту** (`project_show` → `language`): що зроблено, без дат і
  тривалості. Запізнілий `work_add` у закритий день відмовляє: пиши до `close_at` або `day_reopen` → `work_add` → `day_close`.
- **Робота без тікета** — `work_add(project="<ім'я>", tickets=[…], intervals=[{"start": "…", "end": "…"}],
  description="…")`, час — Варшава.
- **Логування в Jira — не крок виконавця.** `log_preview` можна викликати будь-коли (нічого не
  пише); `log_commit` — лише за явним словом замовника.
- Без MCP-клієнта: `$CODEINTEL_DIR/bin/mcp-call.sh worklog tools/call
  '{"name":"work_start","arguments":{"project":"<name>","tickets":["<ключ>"],"description":"…"}}'`.
