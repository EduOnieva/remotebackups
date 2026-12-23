# Development

Python 3.13, FastAPI with uvicorn, pydantic for the configuration and the records, croniter
for the schedule, a dependency-free page in plain JavaScript. The package is `remotebackups`
under `src/`, installed into a virtualenv with [uv](https://docs.astral.sh/uv/).

```bash
make install           # uv sync --frozen
make check             # lock check, ruff and the workflow linters, mypy --strict, unit and web tests, coverage gate 85 %
make lock-check        # uv lock --check: pyproject.toml and uv.lock agree
make lint              # ruff format --check and ruff check; zizmor and actionlint on the workflows (needs Docker); no changes
make type              # mypy --strict
make test              # unit and web tests with the coverage gate
make fmt               # ruff format and the auto-fixes
make build             # docker build -t remotebackups:dev .
make run               # build, then docker compose up with that image (compose/docker-compose.dev.yml)
make test-integration  # the compose stack in compose/: real sshd, the image, pytest, then a docker stop mid-run
make test-page         # the page in headless Chromium (downloaded on first use), against the app with a fake engine
make clean             # remove the virtualenv, the tool caches, coverage data and __pycache__
```

`make check` is `lock-check`, `lint`, `type` and `test` in that order.

## Layout

```
src/remotebackups/
  app.py          the service: wires the parts, owns shutdown order and the remote probe
  cli.py          --version, run, check-config, print-config, print-example-config, run-once, healthcheck
  scheduler.py    the cron loop; re-reads the expression every minute, skips when paused
  clock.py        time as a dependency, so tests never sleep
  notify.py       the webhook messages: which runs and checks deserve one, sent off the loop
  logging_setup.py
                  logging to stderr; uvicorn's access log kept to warnings
  paths.py        where files live: /config, the runtime dir, /run/secrets
  config/         schema.py (pydantic models), env.py (variables, FILE__), loader.py (the file plus the
                  environment's own settings, validated), editor.py (a save from the page), paused.py,
                  config.example.yaml (the template written on first start)
  sync/           engine.py (one run at a time), command.py (the rsync argv), executor.py (the process,
                  signals), ssh.py (key copy, ssh config, probe), history.py (records on disk),
                  log.py (the per-run log with its cap), stats.py (--stats parsing), exit_codes.py,
                  models.py (the run record, a folder's result and its statistics)
  truenas/        client.py (the DDP WebSocket call, blocking), service.py (cache, de-duplicated warnings),
                  models.py (pools and alerts as the UI shows them)
  web/            app.py, api.py, auth.py (the tokens and the guard), oidc.py (the sign-in),
                  settings.py (the settings API), health.py, pages.py, sse.py, schemas.py,
                  services.py (the protocols the web layer needs), static/ (app.js, settings.js,
                  login.js, app.css, favicon.svg), templates/ (index.html, login.html)
tests/
  unit/           one module per source module; fake rsync, ssh, ssh-keygen and sshpass binaries in tests/fakes/bin,
                  FakeClock, the control file and the web layer's fakes in tests/fakes
  web/            the API through httpx against the ASGI app, with fake engine and TrueNAS
  page/           the page in a browser through Playwright, against the same app in uvicorn
  integration/    against the compose stack: real sshd, key and password users, a stop mid-run
compose/          the integration stack, its sshd image, make run's override, and the pin of the actionlint image
scripts/          only_patch_updates.py: reads a Dependabot commit for the workflow "Security updates"
docs/wiki/        these pages; pushed to the GitHub wiki
```

The rule that shapes most of it: everything with a side effect (time, processes, the
network) is behind a small interface, so the unit tests run in seconds and the integration
stack is the only place a real ssh happens.

## Tests

- **Unit** (`tests/unit`): the fake binaries on `PATH` record their arguments and are
  steered through a control file under a temporary `HOME`, so a test can make `rsync` fail
  with exit 23 after printing a stats block, or make `ssh` hang. `FakeClock` moves time by
  hand. Fixtures take the real shape of the data: a run record is built with the real model,
  a config with the real schema.
- **Web** (`tests/web`): every endpoint, the CSRF guard, the SSE stream against a log file
  that grows, the custom files.
- **Page** (`tests/page`, `make test-page`): the real page in headless Chromium through
  Playwright, against the web app with the fake engine, served by uvicorn on a free port.
  The tests click what a person clicks: Run and its confirm dialog, the toggles, Stop, the
  runs and folders cards, Check now, the Settings card and the dialog of a folder; they
  check the live log, the toasts, that values from the configuration are shown as text, the
  phone layout, and that a save from the page writes the real `config.yaml`. Playwright and its pytest
  plugin are their own dependency group, `page`, installed by default but never into the
  image, which installs no group.
- **Integration** (`tests/integration`, `make test-integration`): the image under test
  against a real `sshd` with a key user and a password user, started by Compose; then
  `compose/stop-test.sh` starts a slow run and stops the container, asserting exit 0 within
  the grace period and a *cancelled* record. The stack runs the container as the example
  compose files do, read-only and with `DAC_READ_SEARCH` as its one capability, so a change
  that writes elsewhere or needs another capability fails here.

`make check` is what the CI quality job runs; `make test-page` has a job of its own. `pytest -k name` and `uv run pytest tests/web`
work as usual; `filterwarnings = error`, so a deprecation fails the test that triggers it.

## CI and the images

Every push to `main` and `develop`, and every pull request, runs: the quality job on
Python 3.13 and 3.14 (the latter informational), the browser tests, an amd64 image build with a smoke test, the integration stack
against that very image, and an arm64 build. The Release workflow publishes images on pushes
to `main` and `develop` and on tags:

| Event | Tags published |
|---|---|
| push to `develop` | `develop` |
| push to `main` | `latest` |
| tag `vX.Y` | `X.Y` and `X` |
| every Tuesday, and on demand | `latest`, `X.Y` and `X` rebuilt from `main` |
| a patch security update merged by itself (below) | `latest`, `X.Y` and `X` rebuilt from `main`, then `develop` |

Nothing is pushed before it is tested: the Release workflow first builds the amd64 image and
runs the integration stack against it, and the amd64 image it then pushes is that same
build. The weekly and on-demand runs end with a Trivy scan of that image, which fails the run
when a vulnerability has a fix the image lacks, whatever its severity; the image is already
published by then, since a rebuilt image is better than the one it replaces. A failed Tuesday
run therefore means either a broken build or something to ship.

Images go to Docker Hub and GHCR for amd64 and arm64, with provenance and an SBOM. The
runtime image is Alpine with rsync, openssh-client, sshpass and tini, plus the locked
virtualenv, shipped as a single layer. The Python base image and uv are pinned by tag and
digest. The build runs `apk upgrade` and every published image is built without the layer
cache, so Alpine's fixes for the base image's own packages arrive with each build, the
weekly one included. pip, the other interpreter tooling, SQLite, the C headers and CPython's
test modules are removed, and with one layer they are not left behind underneath; the only
Python packages present are the application's. To scan a build:

```bash
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock aquasec/trivy image remotebackups:dev
```

Actions are pinned to commit SHAs; Dependabot keeps them, the Python lock file, the base
images and the images named in the test and demo compose files current, grouped, with a
14-day cooldown after a release; a major update comes by itself, and a security fix follows
its own path (below). Its configuration is read from `main`.

The workflows hold only what they need. None has a permission at the workflow level
beyond reading the code. The release job alone may write packages. The job of *Security
updates* may merge a pull request, merge `main` into `develop` and start Release: that is
the widest token here, which is why that workflow runs only from its copy on `main` and
never checks out a pull request. No checkout leaves its token in the working copy, and a
newer CI run on the same branch replaces the one in progress. The Docker Hub credentials are the secrets of a GitHub environment, `release`,
which only `main`, `develop` and `v*` tags may use, so no other branch's workflow and no job
of the CI workflow can read them. `make lint` holds the workflows to all of this with
zizmor's strictest persona and with actionlint.

In the repository's settings, rulesets keep `main` from being force-pushed or deleted and
`v*` tags from being moved or deleted, a workflow that declares no permissions gets a
read-only token, and CodeQL's default setup scans the Python, the JavaScript and the
workflows on `main` and on pull requests into it.

## Updates of what remotebackups depends on

Three things keep the published images current, each in its own way:

| What | How it arrives |
|---|---|
| The Alpine packages | By themselves, at every build: so every Tuesday at the latest |
| A newer version of a Python package, an Action or an image | Dependabot opens a pull request against `develop`, weekly, 14 days after the version came out. Minor and patch updates come together, a major one by itself. A person merges it; it is in `latest` at the next release |
| A **security fix** for a Python package | Dependabot opens a pull request against `main` at once, without the 14 days. A **patch** update (1.2.3 to 1.2.4) merges by itself when CI is green; anything bigger waits for a person |

The third row is the workflow *Security updates*. It merges a pull request only when CI
succeeded on it, Dependabot opened it against `main`, it has one commit of Dependabot's that
changes nothing but `pyproject.toml` and `uv.lock`, and every update in it is a patch. Then
it starts the Release workflow on `main`, which tests the image and publishes `latest`,
`X.Y` and `X`, merges `main` into `develop`, and starts Release there for the `develop`
image. When that last merge does not go through by itself, the run says so, and it is done
by hand.

- **What a patch is** is read from Dependabot's commit message by
  `scripts/only_patch_updates.py`, which says no to whatever is unclear. An entry that states
  its kind of update is judged by that. One that does not, as for a package that only
  another package asks for, is judged by the two versions the message gives for it, and
  only a plain three-part version whose last part grew counts. The script and its tests are
  the same as in the repository pdftunnel.
- **It needs two settings of the repository:** *Dependabot alerts* and *Dependabot security
  updates*. Without them no such pull request is ever opened, and the workflow does nothing.
- **A fix that comes as a minor or a major update is not merged:** its pull request stays
  open, with CI's result on it. Move it to `develop` (`gh pr edit N --base develop`) to ship
  it with the next release, or merge it by hand.
- **After such a merge `main` has a commit that no release names.** The image still says the
  version of the last release, as it does after a Tuesday rebuild.
- **The workflow never runs a pull request's code.** It runs from its copy on `main`, checks
  out `main` only, and changes things through GitHub's API, so its token is never in a
  working copy.

## Branches and releases

Work happens on `develop`. A release:

1. Set `version` in `pyproject.toml` (two parts: after 2.5 comes 2.6), run `uv lock` so the
   lock file carries it, turn the changelog's *Unreleased* section into the version with the
   date, and move the tag examples in the README and in the wiki's Installation and API pages.
2. Commit on `develop`, fast-forward `main` to it, tag `vX.Y`, push both branches and the
   tag. The Release workflow refuses a tag that does not match the package version, and the
   tag cannot be moved afterwards.
3. Create the GitHub release from the tag with the changelog section as its notes.
4. Publish the wiki as below.

Commit messages are semantic (`fix:`, `feat:`, `docs:`, `ci:`, `build:`, `refactor:`,
`style:`, `chore:`) with a short title and one explanatory paragraph.

## The wiki

These pages live in `docs/wiki/` in the repository, so they are versioned with the code
and reviewed like it. Publishing them:

```bash
git clone git@github.com:EduOnieva/remotebackups.wiki.git /tmp/wiki
cp docs/wiki/*.md /tmp/wiki/ && cd /tmp/wiki && git add -A && git commit -m "Sync from docs/wiki" && git push
```

## Contributing

Issues are disabled on the repository. A pull request against `develop` with a passing
`make check` is welcome; a security problem goes through the private channel in
[SECURITY.md](https://github.com/EduOnieva/remotebackups/blob/main/SECURITY.md).
