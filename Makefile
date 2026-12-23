UV ?= uv
PY_TARGETS := src/remotebackups tests scripts
IMAGE ?= remotebackups:dev
TEST_STACK := docker compose -f compose/docker-compose.test.yml
# Services the integration run builds; empty builds them all. CI loads the app image its
# image job built, sets APP_IMAGE to it and builds only the rest
TEST_BUILD ?=

.PHONY: install fmt lint type test test-page lock-check check build run test-integration clean

install:  ## Create the virtualenv from the lock file
	$(UV) sync --frozen

fmt:  ## Format and auto-fix
	$(UV) run ruff format $(PY_TARGETS)
	$(UV) run ruff check --fix $(PY_TARGETS)

# The workflows too: zizmor offline (the audits that query GitHub need a token), and actionlint
# from its author's image, named in a Dockerfile so that Dependabot keeps tag and digest current
lint:  ## Formatting and lint checks, no changes
	$(UV) run ruff format --check $(PY_TARGETS)
	$(UV) run ruff check $(PY_TARGETS)
	$(UV) run zizmor --offline --persona auditor .
	docker run --rm -v "$(CURDIR):/repo:ro" -w /repo \
		$$(sed -n 's/^FROM //p' compose/actionlint.Dockerfile) -color

type:  ## Strict type check
	$(UV) run mypy

test:  ## Unit and web tests with the coverage gate
	$(UV) run pytest --cov --cov-report=term-missing

# Chromium is downloaded once into Playwright's own cache; --with-deps (CI) adds its libraries
test-page:  ## The page in a headless browser, against the app with a fake engine
	$(UV) run playwright install chromium
	$(UV) run pytest tests/page

lock-check:  ## Fail if pyproject.toml and uv.lock disagree
	$(UV) lock --check

check: lock-check lint type test  ## Everything the quality CI job runs

build:  ## Build the image for this machine
	docker build -t $(IMAGE) .

run: build  ## Run the app-only compose file against the local image
	IMAGE=$(IMAGE) docker compose -f docker-compose.yaml -f compose/docker-compose.dev.yml up

test-integration:  ## Real sshd + the image under test; then docker stop mid-run
	$(TEST_STACK) down -v --remove-orphans
	$(TEST_STACK) build $(TEST_BUILD)
	$(TEST_STACK) up --abort-on-container-exit --exit-code-from tests tests
	./compose/stop-test.sh
	$(TEST_STACK) down -v

clean:
	rm -rf .venv .ruff_cache .mypy_cache .pytest_cache .coverage htmlcov
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
