# tracegrid-eu — thin wrapper around the repo's real entry points.
# Domain subcommands are not wrapped on purpose: call them directly,
# e.g. `python -m pipeline joins` (see pipeline/__main__.py for all).

PY ?= $(shell [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3)

.PHONY: help setup run report audit size

help: ## show available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-8s %s\n", $$1, $$2}'

setup: ## create .venv and install requirements
	python3 -m venv .venv
	.venv/bin/pip install -r requirements.txt

run: ## run the pipeline: make run ARGS="joins" (any python -m pipeline subcommand)
	$(PY) -m pipeline $(ARGS)

report: ## regenerate research/registry_report.md from sources/registry.jsonl
	$(PY) research/pipeline_research.py report

audit: ## pre-push hygiene: GitHub 100 MB limit, forbidden paths, credential patterns
	@fail=0; \
	big=$$(git ls-files -z | xargs -0 stat -f '%z %N' | awk '$$1 > 104857600'); \
	if [ -n "$$big" ]; then echo "FAIL: tracked files >100 MB:"; echo "$$big"; fail=1; \
	else echo "ok: no tracked file exceeds 100 MB"; fi; \
	bad=$$(git ls-files | grep -Ei '(^|/)(auth\.json|\.secrets$|opencode_home|__pycache__|\.DS_Store)' || true); \
	if [ -n "$$bad" ]; then echo "FAIL: forbidden paths tracked:"; echo "$$bad"; fail=1; \
	else echo "ok: no forbidden paths tracked"; fi; \
	sec=$$(git grep --cached -I -lEi 'AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]|github_pat[_]|sk-[A-Za-z0-9]{20}|[-]{5}BEGIN|Authorization: *Bearer|password *[=:]' || true); \
	if [ -n "$$sec" ]; then echo "FAIL: credential-pattern hits in:"; echo "$$sec"; fail=1; \
	else echo "ok: no credential patterns in tracked content"; fi; \
	exit $$fail

size: ## show tracked-file count, tracked content size, and .git size
	@echo "tracked files: $$(git ls-files | wc -l | tr -d ' ')"; \
	git ls-files -z | xargs -0 stat -f%z | awk '{s+=$$1} END {printf "tracked content: %.1f MB\n", s/1024/1024}'; \
	du -sh .git | awk '{print ".git:        " $$1}'
