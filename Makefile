# РАДАР — dev-команды.
# Источник истины зависимостей — *.in; *.txt регенерируется через pip-compile.

.PHONY: help lock lock-upgrade sync install-dev test lint-js format-js

PIP_COMPILE := pip-compile --generate-hashes --resolver=backtracking
# Версия должна совпадать с additional_dependencies в .pre-commit-config.yaml.
BIOME_VERSION := 1.9.4
BIOME := npx --yes @biomejs/biome@$(BIOME_VERSION)

help:
	@echo "Цели:"
	@echo "  lock           регенерирует requirements*.txt из requirements*.in"
	@echo "  lock-upgrade   то же + --upgrade: поднимает пины до верхних границ"
	@echo "  sync           устанавливает ровно то, что в lockfile (pip-sync)"
	@echo "  install-dev    ставит prod + dev зависимости с проверкой хэшей"
	@echo "  test           запускает pytest"
	@echo "  lint-js        проверяет JS в static/ через Biome"
	@echo "  format-js      форматирует JS в static/ через Biome (in-place)"

lock:
	$(PIP_COMPILE) --output-file=requirements.txt requirements.in
	$(PIP_COMPILE) --allow-unsafe --output-file=requirements-dev.txt requirements-dev.in

lock-upgrade:
	$(PIP_COMPILE) --upgrade --output-file=requirements.txt requirements.in
	$(PIP_COMPILE) --upgrade --allow-unsafe --output-file=requirements-dev.txt requirements-dev.in

sync:
	pip-sync requirements.txt requirements-dev.txt

install-dev:
	pip install --require-hashes -r requirements.txt -r requirements-dev.txt

test:
	python -m pytest tests/

lint-js:
	$(BIOME) check static/

format-js:
	$(BIOME) check --write static/
