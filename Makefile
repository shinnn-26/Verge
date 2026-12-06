PYTHON ?= .venv/bin/python
PIP ?= .venv/bin/pip
PORT ?= 8000

.PHONY: setup run stage3d benchmark test warm-cache clean

setup:
	python3 -m venv .venv || (rm -rf .venv && python3 -m venv --without-pip .venv && curl -fsSL https://bootstrap.pypa.io/get-pip.py -o /tmp/get-pip.py && $(PYTHON) /tmp/get-pip.py -q && rm -f /tmp/get-pip.py)
	$(PIP) install -q -r requirements.txt
	@echo "Verge Python environment ready."

stage3d:
	./node_modules/.bin/esbuild src/three/processStage.ts --bundle --minify --format=iife --target=es2020 --outfile=web/static/stage3d.js

run:
	@echo "Starting Verge control room at http://localhost:$(PORT)"
	LLM_PROVIDER=$${LLM_PROVIDER:-cached} $(PYTHON) -m uvicorn web.api:app --host 0.0.0.0 --port $(PORT)

benchmark:
	$(PYTHON) -m benchmarks.run_benchmarks --runs 3

warm-cache:
	$(PYTHON) -m benchmarks.run_benchmarks --runs 1 --warm-cache

test:
	$(PYTHON) -m pytest -v

clean:
	rm -rf data/verge_live.db data/verge_policy.json .pytest_cache
