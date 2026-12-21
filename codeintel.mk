# ===========================================================
# Оверлей «Код-інтелект» — цілі перевірок (підключає Makefile проєкту).
# Підключається з Makefile репозиторію рядком
#   -include $(CODEINTEL_DIR)/codeintel.mk
# Немає цього файла — Makefile поводиться як без оверлею.
#
# Сторожі (import-linter, depguard, dependency-cruiser) і правила Semgrep — проєктні: їхні конфігурації лежать у
# приватному оверлеї ($(CODEINTEL_PRIVATE_DIR), типово — <ядро>/private, інакше сусідня тека codeintel-private), а теки, які вони
# перевіряють, задає $(CODEINTEL_PRIVATE_DIR)/codeintel.mk (CI_PY_DIR, CI_GO_DIR, CI_TS_DIRS). Не задано —
# сторож пропускається з повідомленням.
#
# Усе біжить у тимчасових контейнерах, код монтується ЛИШЕ read-only.
# Перевіряється дерево, з якого запущено make ($(CURDIR)): головний чекаут
# або робоче дерево гілки.
# ===========================================================

CODEINTEL_PRIVATE_DIR ?= $(if $(wildcard $(CODEINTEL_DIR)/private/.),$(abspath $(CODEINTEL_DIR)/private),$(abspath $(CODEINTEL_DIR)/../codeintel-private))
export CODEINTEL_PRIVATE_DIR
# Проєктні налаштування сторожів (теки й, за потреби, інші шляхи нижче) — з приватного оверлею.
-include $(CODEINTEL_PRIVATE_DIR)/codeintel.mk

# Конфігурації сторожів: <CI_GUARDS_DIR>/py/importlinter.ini, go/golangci.yml, ts/depcruise.cjs,
# ts/known-violations-<пакет>.json. Правила Semgrep: <CI_SEMGREP_ROOT>/semgrep/, фікстури
# <CI_SEMGREP_ROOT>/semgrep-tests/tree/, список пропусків <CI_SEMGREP_ROOT>/semgrep.ignore.
CI_GUARDS_DIR   ?= $(CODEINTEL_PRIVATE_DIR)/guards
CI_SEMGREP_ROOT ?= $(CODEINTEL_PRIVATE_DIR)
# Теки дерева, які перевіряють сторожі (порожньо — сторож пропускається).
CI_PY_DIR  ?=
CI_GO_DIR  ?=
CI_TS_DIRS ?=

# Сторожі НЕ монтують дерево: вони працюють на санітизованій копії (bin/safe-copy.sh,
# rsync без .env*, secrets.env, deploy/, *.pem, *.key, _data/, .claude/, .git, node_modules)
# у кеші оверлею. Рішення 12.11.2026: секрети не монтуються в контейнери код-інтелекту зовсім.
CODEINTEL_TREE  := $(CURDIR)
# Проєкт дерева: з реєстру за каталогом (чекаут або робоче дерево wt-*); змінна CODEINTEL_PROJECT перевизначає.
# Рекурсивне присвоєння: docker запускається лише там, де значення потрібне.
CODEINTEL_PROJECT ?= $(shell $(CODEINTEL_DIR)/bin/projects.sh which $(CURDIR) 2>/dev/null)
CI_COPY         := $(CODEINTEL_DIR)/.cache/copies/$(subst /,_,$(CURDIR))

CI_PY_IMAGE   := codeintel-guard-py:importlinter-2.15
CI_TS_IMAGE   := codeintel-guard-ts:depcruise-18.7.0
# golangci-lint v2.15.0 — реліз 2026-10-16
CI_GO_IMAGE   := golangci/golangci-lint:v2.15.0@sha256:fbfcfd12a6f8d7f1b97b3362ca80fc2a244d46863148c73cb88e7793af96c481
# semgrep 1.183.0 — реліз 2026-10-29
CI_SG_IMAGE   := semgrep/semgrep:1.183.0@sha256:2e45517a85e13a9cca14a2a00df6bb48affd66b8ebfae1b0991cd57578362fb0
CI_LIMITS     := --cpus 2 --memory 2g
CI_RO         := -v $(CI_COPY):/src:ro

# Каталог машинних звітів сторожів (його задає лише прогонник сервісу rules). Порожній — цілі робляться як завжди.
CI_REPORTS ?=

# Додаткові гейти, які Makefile проєкту може виконати у своєму конвеєрі доставки
# (змінна оголошується порожньою в базовому Makefile проєкту).
SHIP_EXTRA_GATES += codeintel-guards

.PHONY: codeintel-help codeintel-images codeintel-copy codeintel-guards codeintel-arch-py \
        codeintel-arch-go codeintel-arch-ts codeintel-semgrep codeintel-semgrep-selftest codeintel-semgrep-all \
        codeintel-status codeintel-reindex codeintel-serena-sync codeintel-check-updates

codeintel-help: ## [оверлей] Цілі «Код-інтелекту»
	@echo 'codeintel-guards      — усі сторожі (гейт): arch-py arch-go arch-ts semgrep'
	@echo 'codeintel-arch-py     — import-linter для $(or $(CI_PY_DIR),<CI_PY_DIR не задано>)/'
	@echo 'codeintel-arch-go     — depguard (golangci-lint) для $(or $(CI_GO_DIR),<CI_GO_DIR не задано>)/'
	@echo 'codeintel-arch-ts     — dependency-cruiser для $(or $(CI_TS_DIRS),<CI_TS_DIRS не задано>)'
	@echo 'codeintel-semgrep     — правила Semgrep, лише ERROR (гейт)'
	@echo 'codeintel-semgrep-all — правила Semgrep разом із WARNING-підказками (не гейт)'
	@echo 'codeintel-status      — стан сервісів MCP'
	@echo 'codeintel-reindex     — переіндексувати граф коду: [CODEINTEL_PROJECT=<проєкт>, типово за каталогом] [REF=гілка, типово branch проєкту]'
	@echo 'codeintel-serena-sync — дзеркало Serena свіже ЗАРАЗ: повний прохід синхронізації й очікування його кінця'
	@echo 'codeintel-check-updates — що запінено в ядрі проти найновіших релізів (PyPI, npm, Go, образи, специфікація MCP); лише читання'
	@echo 'Дерево: $(CODEINTEL_TREE)   оверлей: $(CODEINTEL_DIR)   приватний: $(CODEINTEL_PRIVATE_DIR)'

codeintel-images: ## [оверлей] Зібрати образи сторожів, якщо їх немає
	@docker image inspect $(CI_PY_IMAGE) >/dev/null 2>&1 || docker build -q -t $(CI_PY_IMAGE) $(CODEINTEL_DIR)/guards/py >/dev/null
	@docker image inspect $(CI_TS_IMAGE) >/dev/null 2>&1 || docker build -q -t $(CI_TS_IMAGE) $(CODEINTEL_DIR)/guards/ts >/dev/null

codeintel-copy:
	@$(CODEINTEL_DIR)/bin/safe-copy.sh --project $(CODEINTEL_PROJECT) $(CODEINTEL_TREE) $(CI_COPY)

codeintel-guards: codeintel-arch-py codeintel-arch-go codeintel-arch-ts codeintel-semgrep-selftest codeintel-semgrep ## [оверлей] Усі сторожі архітектури й Semgrep
	@echo '[codeintel] усі сторожі зелені: $(CODEINTEL_TREE)'

ifeq ($(strip $(CI_REPORTS)),)
codeintel-arch-py: codeintel-images codeintel-copy
ifeq ($(strip $(CI_PY_DIR)),)
	@echo '[codeintel] import-linter: пропущено (CI_PY_DIR не задано в $(CODEINTEL_PRIVATE_DIR)/codeintel.mk)'
else
	@echo '[codeintel] import-linter: $(CI_PY_DIR)/'
	@docker run --rm --network none $(CI_LIMITS) $(CI_RO) \
	  -v $(CI_GUARDS_DIR)/py:/cfg:ro -w /src/$(CI_PY_DIR) \
	  -e PYTHONPATH=/src/$(CI_PY_DIR) -e PYTHONDONTWRITEBYTECODE=1 \
	  $(CI_PY_IMAGE) --config /cfg/importlinter.ini --no-cache
endif

codeintel-arch-go: codeintel-copy
ifeq ($(strip $(CI_GO_DIR)),)
	@echo '[codeintel] depguard: пропущено (CI_GO_DIR не задано в $(CODEINTEL_PRIVATE_DIR)/codeintel.mk)'
else
	@echo '[codeintel] depguard: $(CI_GO_DIR)/'
	@docker volume create codeintel-gomod >/dev/null
	@docker run --rm $(CI_LIMITS) $(CI_RO) -v codeintel-gomod:/go/pkg/mod \
	  -v $(CI_GUARDS_DIR)/go:/cfg:ro -e GOTOOLCHAIN=local -e GOFLAGS=-buildvcs=false \
	  -w /src/$(CI_GO_DIR) $(CI_GO_IMAGE) \
	  golangci-lint run --config /cfg/golangci.yml ./...
endif

codeintel-arch-ts: codeintel-images codeintel-copy
	@[ -n "$(strip $(CI_TS_DIRS))" ] || echo '[codeintel] dependency-cruiser: пропущено (CI_TS_DIRS не задано в $(CODEINTEL_PRIVATE_DIR)/codeintel.mk)'
	@for pkg in $(CI_TS_DIRS); do \
	  echo "[codeintel] dependency-cruiser: $$pkg/"; \
	  docker run --rm --network none $(CI_LIMITS) $(CI_RO) \
	    -v $(CI_GUARDS_DIR)/ts:/cfg:ro -w /src/$$pkg $(CI_TS_IMAGE) \
	    -c /cfg/depcruise.cjs --ignore-known /cfg/known-violations-$$pkg.json \
	    --output-type err src || exit 1; \
	done

codeintel-semgrep-selftest:
	@$(CODEINTEL_DIR)/bin/semgrep-selftest.sh $(CI_SEMGREP_ROOT) $(CI_SG_IMAGE)

codeintel-semgrep: codeintel-copy
	@echo '[codeintel] semgrep (ERROR): правила $(CI_SEMGREP_ROOT)/semgrep'
	@$(CODEINTEL_DIR)/bin/semgrep-gate.sh $(CI_COPY) $(CI_SEMGREP_ROOT)/semgrep $(CI_SG_IMAGE) ERROR

else
# ---- CI_REPORTS задано: ті самі сторожі, але з машинними звітами (прогонник сервісу rules) -------------------
# Звіти лягають лише в $(CI_REPORTS) (кеш оверлею), у дерево проєкту не пишеться нічого. Кожна ціль друкує в термінал той
# самий текст, що й без CI_REPORTS, і виходить з тим самим кодом сторожа; код виходу сторожа додатково лежить у <звіт>.rc,
# бо make віддає лише «2», а прогонникові потрібно відрізнити «є знахідки» від збою інфраструктури (125–127).
# Базові лінії (known-violations) тут НЕ застосовуються: звіт приходить повним, виключення з причиною робить сервіс.
CI_REPORTS_ABS := $(abspath $(CI_REPORTS))

codeintel-arch-py: codeintel-images codeintel-copy
ifeq ($(strip $(CI_PY_DIR)),)
	@echo '[codeintel] import-linter: пропущено (CI_PY_DIR не задано в $(CODEINTEL_PRIVATE_DIR)/codeintel.mk)'
else
	@echo '[codeintel] import-linter: $(CI_PY_DIR)/'
	@mkdir -p $(CI_REPORTS_ABS)
	@rc=0; docker run --rm --network none $(CI_LIMITS) $(CI_RO) \
	  -v $(CI_GUARDS_DIR)/py:/cfg:ro -w /src/$(CI_PY_DIR) \
	  -e PYTHONPATH=/src/$(CI_PY_DIR) -e PYTHONDONTWRITEBYTECODE=1 \
	  $(CI_PY_IMAGE) --config /cfg/importlinter.ini --no-cache > $(CI_REPORTS_ABS)/py-architecture.log 2>&1 || rc=$$?; \
	  cat $(CI_REPORTS_ABS)/py-architecture.log; echo $$rc > $(CI_REPORTS_ABS)/py-architecture.rc; exit $$rc
endif

codeintel-arch-go: codeintel-copy
ifeq ($(strip $(CI_GO_DIR)),)
	@echo '[codeintel] depguard: пропущено (CI_GO_DIR не задано в $(CODEINTEL_PRIVATE_DIR)/codeintel.mk)'
else
	@echo '[codeintel] depguard: $(CI_GO_DIR)/'
	@mkdir -p $(CI_REPORTS_ABS)
	@docker volume create codeintel-gomod >/dev/null
	@rc=0; docker run --rm $(CI_LIMITS) $(CI_RO) -v codeintel-gomod:/go/pkg/mod \
	  -v $(CI_GUARDS_DIR)/go:/cfg:ro -v $(CI_REPORTS_ABS):/reports -e GOTOOLCHAIN=local -e GOFLAGS=-buildvcs=false \
	  -w /src/$(CI_GO_DIR) $(CI_GO_IMAGE) \
	  golangci-lint run --config /cfg/golangci.yml --output.text.path=stdout \
	  --output.sarif.path=/reports/go-architecture.sarif ./... || rc=$$?; \
	  echo $$rc > $(CI_REPORTS_ABS)/go-architecture.rc; exit $$rc
endif

# На пакет: звіт JSON (ts-<пакет>.json) і код depcruise (ts-<пакет>.rc); у термінал і в код виходу — depcruise-fmt -e -T err
# на тому самому JSON (той самий текст, ненульовий код за помилок рівня error).
codeintel-arch-ts: codeintel-images codeintel-copy
	@[ -n "$(strip $(CI_TS_DIRS))" ] || echo '[codeintel] dependency-cruiser: пропущено (CI_TS_DIRS не задано в $(CODEINTEL_PRIVATE_DIR)/codeintel.mk)'
	@mkdir -p $(CI_REPORTS_ABS)
	@fail=0; for pkg in $(CI_TS_DIRS); do \
	  echo "[codeintel] dependency-cruiser: $$pkg/"; \
	  rc=0; docker run --rm --network none $(CI_LIMITS) $(CI_RO) \
	    -v $(CI_GUARDS_DIR)/ts:/cfg:ro -w /src/$$pkg $(CI_TS_IMAGE) \
	    -c /cfg/depcruise.cjs --output-type json src \
	    > $(CI_REPORTS_ABS)/ts-$$pkg.json 2> $(CI_REPORTS_ABS)/ts-$$pkg.log || rc=$$?; \
	  echo $$rc > $(CI_REPORTS_ABS)/ts-$$pkg.rc; \
	  docker run --rm --network none $(CI_LIMITS) -v $(CI_REPORTS_ABS):/reports:ro --entrypoint depcruise-fmt \
	    $(CI_TS_IMAGE) -e -T err /reports/ts-$$pkg.json || fail=1; \
	done; exit $$fail

codeintel-semgrep-selftest:
	@mkdir -p $(CI_REPORTS_ABS)
	@rc=0; $(CODEINTEL_DIR)/bin/semgrep-selftest.sh $(CI_SEMGREP_ROOT) $(CI_SG_IMAGE) > $(CI_REPORTS_ABS)/semgrep-selftest.log 2>&1 || rc=$$?; \
	  cat $(CI_REPORTS_ABS)/semgrep-selftest.log; echo $$rc > $(CI_REPORTS_ABS)/semgrep-selftest.rc; exit $$rc

codeintel-semgrep: codeintel-copy
	@echo '[codeintel] semgrep (ERROR): правила $(CI_SEMGREP_ROOT)/semgrep'
	@$(CODEINTEL_DIR)/bin/semgrep-gate.sh $(CI_COPY) $(CI_SEMGREP_ROOT)/semgrep $(CI_SG_IMAGE) ERROR $(CI_REPORTS_ABS)
endif

codeintel-semgrep-all: codeintel-copy
	@$(CODEINTEL_DIR)/bin/semgrep-gate.sh $(CI_COPY) $(CI_SEMGREP_ROOT)/semgrep $(CI_SG_IMAGE) ALL
codeintel-status: ## [оверлей] Стан сервісів MCP через dev-proxy
	@$(CODEINTEL_DIR)/bin/status.sh

codeintel-reindex: ## [оверлей] Переіндексувати граф коду: make codeintel-reindex [CODEINTEL_PROJECT=<ім'я з codeintel-projects.yaml>] [REF=<ref>]
	@$(CODEINTEL_DIR)/services/graph/reindex.sh $(if $(CODEINTEL_PROJECT),--project $(CODEINTEL_PROJECT)) $(REF)

codeintel-serena-sync: ## [оверлей] Дзеркало Serena свіже зараз: повний прохід синхронізації (зазвичай — за подіями файлів)
	@$(CODEINTEL_DIR)/bin/serena-sync-now.sh

codeintel-check-updates: ## [оверлей] Запінене в ядрі проти найновіших релізів; лише читання, нічого не оновлює
	@$(CODEINTEL_DIR)/bin/check-updates.sh $(ARGS)
