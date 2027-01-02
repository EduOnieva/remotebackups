# remotebackups
 
Scheduled rsync backups of folders to another host over SSH, with a web page. Python 3.13, FastAPI + uvicorn, pydantic, croniter, a page in plain JavaScript. One Docker image (Alpine), public on Docker Hub and GHCR. The repository is **public**, and so is this file: it is in git since 7 December 2026.
 
## Current work: release 3.0
 
- **The plan is `docs/plan-3.0.md`.** It was written on 22 December 2026, after release 2.11, and Eduardo decided every point in it that day. It holds ten steps in their order; each says what was found, what is built, the files and the tests. Read it in full before you work on any step.
- Work **one step at a time**, in the plan's order. Before a step, say in a few lines what you are about to build; where the plan says "open", settle that point with him first. At the end of a step: `make check` passes, the changelog's "Unreleased" section says what changed, then **stop and report**, with the diff and the commit message you propose. Do not commit before his yes, and do not start the next step without his word.
- **Nothing of 3.0 is pushed or tagged before all of it is done.** Every push to `develop` publishes the `develop` image, and a half-moved set of settings must not go out.
- The plan's "Tried" and "Read" lines carry their date. Run a check again here before you rely on it: versions move.
- If the plan and the code disagree, or something is not said: **ask**. Do not guess, and do not fill a gap with a design of your own without saying so.
- When a step is done, write one line under its heading that says so, with the date. The file must stay a true list of what is open.
- `docs/proposed-changes.md` is the record of the work before: ten proposals of December 2026, all done or declined and released as 2.10. Release 2.11 added the mirror setting, the container without `DAC_OVERRIDE` and the sign-in.
 
## Check the set-up first
 
Eduardo asked for this: steps he does by hand can slip his mind. At the start of every session look at these two things before anything else, and tell him what is missing. If all is in place, say so in one line and go on.
 
- `docs/plan-3.0.md` exists. If it does not: stop and tell him. The file is not in git, so a fresh copy of the repository does not have it; do not write a new plan from what you remember.
- Git must not see `docs/plan-3.0.md`, nor `TOREAD.md` if it lies in the top folder: `git check-ignore -q <name>` succeeds for each. If it fails, tell him, and add that name to `.git/info/exclude` once he says yes.
 
## Commands
 
```bash
make install           # uv sync --frozen
make fmt               # ruff format and the auto-fixes
make check             # lock check, lint, mypy --strict, unit and web tests with the coverage gate
make test              # the unit and web tests alone, with the coverage gate
make lint              # ruff, plus zizmor and actionlint on the workflows (actionlint needs Docker)
make build             # docker build -t remotebackups:dev .
make test-integration  # the compose stack: a real sshd, the image, pytest, then a docker stop mid-run
make test-page         # the page in headless Chromium through Playwright, against the app with a fake engine
```
 
Run `make fmt`, then `make check`, before you say a piece of work is done and before a commit; add `make test-page` when the page or its API changes. A single test: `uv run pytest tests/unit/test_command.py -q`. `docs/wiki/Development.md` has the full list and the layout.
 
## Layout
 
```
src/remotebackups/
  app.py        wires the parts; shutdown order; the remote probe
  cli.py        run, check-config, print-config, print-example-config, run-once, healthcheck
  scheduler.py  the cron loop
  clock.py      time as a dependency
  notify.py     the webhook messages (NOTIFY_URL): which runs and checks deserve one
  config/       schema.py (pydantic models), env.py (variables, FILE__), loader.py (the file
                plus the environment's own settings), editor.py (a save from the page), paused.py
  sync/         engine.py (one run at a time), command.py (the rsync command), executor.py,
                ssh.py (key, ssh config, probe), history.py, log.py, stats.py, exit_codes.py
  truenas/      the status card for a TrueNAS destination
  web/          app.py, api.py, auth.py (the tokens and the guard), oidc.py (the sign-in),
                settings.py (the settings API), health.py, pages.py, sse.py,
                static/ (app.js, settings.js, login.js), templates/ (index.html, login.html)
tests/
  unit/         one module per source module; fake rsync, ssh, ssh-keygen and sshpass in tests/fakes/bin
  web/          every endpoint through httpx against the ASGI app
  page/         the page in a browser (Playwright); the web fakes both share are in tests/fakes/web.py
  integration/  against the compose stack in compose/
scripts/        only_patch_updates.py: reads a Dependabot commit for the workflow "Security updates"
docs/wiki/      the guides (pushed to the GitHub wiki by hand)
```
 
`backup/` is not part of the project. It holds the owner's own deployment files and is not in git. Do not read it, list it or print anything from it.
 
## Rules that shape the code
 
1. **Everything with a side effect is behind a small interface:** time, processes, the network. Unit tests use the fakes and never start a real `ssh` or `rsync`. The integration stack is the only place where a real one runs.
2. **Only one run at a time.** A second start is refused.
3. **Scheduled runs never delete, except in a folder with `mirror: true`.** There every run passes `--delete`. Anywhere else `--delete` is a toggle of a run started by hand, and only for folders with `allow_delete: true`.
4. **The web page keeps no accounts of its own.** It is meant for a tailnet, a LAN or a proxy. Three optional locks (web/auth.py): `WEB_TOKEN`, the sign-in with an OpenID Connect provider (web/oidc.py), and `WEB_READ_TOKEN`, which reads `/api/status` and `/api/pool_status` only. None is a reason to put the page on the open internet. Do not add anything that assumes it is on the open internet, and do not weaken the same-origin guard of the calls that change something, nor the checks of the three locks. The checks of a sign-in (state, nonce, PKCE, the ID token) stay in Authlib, never in our own code. With `WEB_EDIT_CONFIG=true` the page may change `config.yaml` (config/editor.py, web/settings.py): only behind `WEB_TOKEN` or the sign-in, or with no login at all when `WEB_EDIT_WITHOUT_LOGIN=true` says so (a second switch on purpose, as an explicit safety check, refused beside a login; Eduardo decided it on 2 January 2027), never with the read-only token, never a key of the environment, and every save through `config_from_text`, the one check of the file. The page may change the rsync options, and an option can read and write other files: Eduardo accepted on 23 December 2026 that this login is worth a shell in the container, and the Networking guide says so.
5. **Secrets** come from the environment or from `FILE__<VAR>`. Never in `config.yaml`, never on a command line, never in a log line. The private key is copied into the runtime folder and never into `/config`.
6. **The destination is never trusted to be up.** The probe is never fatal, and a destination that does not answer right now is not a health failure. What is one: a scheduled copy that did not end well in time (`schedule.unhealthy_after_hours`; the rule is `copies_stopped` in scheduler.py).
7. **The page is plain JavaScript,** without a framework and without a build step. Keep it so.
 
## Scope of changes
 
- Minimum code that solves the problem; nothing speculative.
- Touch only what the task needs; clean up only your own mess. No unrequested refactors.
- Read the code before editing it; search for an existing helper before writing a new one.
- These rules apply to new and touched code. Don't mass-rewrite existing files to comply.
 
## Comments
 
- A comment explains why: the constraint, the gotcha, the reason for this shape. Delete one that restates the code.
- One line by default, five at most.
- No commented-out code.
- No ticket ids or point-in-time numbers ("43 backups fail"): describe the shape, not the count.
- When a function changes, update its docstring.
- Match the tone of the existing files.
 
## Python style
 
- `mypy --strict` and the ruff rule set in `pyproject.toml` are the law.
- Type every function signature.
- No `cast()`; use `# type: ignore[error-code]` when unavoidable.
- Imports at module level, never inside functions (tests included).
- `pathlib`, not `os.path`. No `print` outside `cli.py`.
- Dates and timezones: stdlib `datetime` + `zoneinfo`.
- pydantic models are strict: unknown keys are refused.
- Line length 100. Run `make fmt` rather than formatting by hand.
 
## Logging
 
- No f-strings in log calls; use lazy args: `logger.info("Sync finished: folder=%s files=%d", folder, count)`.
- `error` means someone must act. Expected or recoverable conditions (a retry, an unreachable host that comes back) are `warning`.
- Keep logs low-noise: no per-iteration `info` inside loops.
- Use qualified keys (`folder_name`, `host_name`), never a bare `name`.
 
## Tests
 
- Run with `make test` (unit and web tests, with the coverage gate at 85 %); `make test-integration` for the compose stack.
- New code comes with its tests in the same piece of work.
- When a test fails, consider a test bug, an implementation bug, or both. Don't assume new code is correct.
- Fixtures take the real shape of the data, not one invented from field names, so a test can't pass by coincidence.
- A fix is a class of problem: look for the other places it applies before closing it.
- `filterwarnings = ["error"]`: a deprecation warning fails the test. Fix the cause, do not silence it.
- A change to the rsync command gets a unit test of the exact argument list, and an integration test when it changes what arrives at the destination.
- Test data uses names such as `nas.example` and `server.example`.
 
## Dependencies and the image
 
- Every dependency is pinned to an exact version (`==`) in `pyproject.toml`, a new or bumped one too; `uv.lock` is committed; `make lock-check` must pass.
- **No new dependency without asking.** The test-only group `page` (Playwright) was accepted on 7 December 2026; item 4 was built without a new dependency. Authlib, httpx2 and itsdangerous were accepted on 22 December 2026 for the sign-in.
- The image installs no dependency group (`uv sync --no-default-groups`): `dev` and `page` are installed by default everywhere else.
- The image is Alpine, one layer, read-only at run time, with every capability dropped but the one that reading other users' files needs (`DAC_READ_SEARCH`); `/config` on the host belongs to root. Do not add anything that needs more.
- GitHub Actions are pinned to commit SHAs; leave them to Dependabot.
- A security fix of a Python package that is a patch update merges into `main` and is published without a person: the workflow *Security updates* and `scripts/only_patch_updates.py` (decided on 23 December 2026). Whatever is unclear there is a "no"; do not widen what it merges without asking.
 
## Git
 
- Branches: `develop` (publishes the `develop` image on every push) -> `main` (publishes `latest`). A tag `vX.Y` publishes `X.Y` and `X`.
- Never commit or push without approval; show the diff and the proposed message first.
- **Never merge into `develop` or `main`, tag, or run the Release workflow unless Eduardo asks in clear words.** People run `latest`.
- Semantic commit messages (`feat:`, `fix:`, `docs:`, `ci:`, `build:`, `refactor:`, `style:`, `chore:`): a short title plus one paragraph that explains why.
- Stage specific files (`git add <file>`), never `git add .`. Don't amend unless asked.
- Commits end with a `Co-Authored-By: Claude <model> <noreply@anthropic.com>` line (decided on 7 December 2026). No "Generated with Claude" in PRs unless he says otherwise.
- Push over SSH, `git push git@github.com:EduOnieva/remotebackups.git <branch>`: the HTTPS token of this laptop lacks the `workflow` scope, so GitHub refuses a push that touches `.github/workflows/`.
- Never stage or commit `TOREAD.md` or anything under `.claude/`. They are the owner's own files. Do not edit `TOREAD.md`. This `CLAUDE.md` is in git: change it only when he asks.
- `docs/proposed-changes.md` and `docs/plan-3.0.md` stay out of git: they are in `.git/info/exclude`, like `TOREAD.md` and his screenshot (decided on 7 and on 22 December 2026).
- Versions have two parts (`2.9`, `2.10`). `docs/wiki/Development.md` has the release steps.
 
## Privacy
 
- This repository is public. Use `nas.example`, `server.example` and the like in code, tests, examples and docs. Never a real host name, address, user name, token or e-mail.
- Never ask Eduardo for the output of `print-config` or for his `config.yaml`, and never paste either into a file: they name his folders and hosts. `print-config --redact` hides the secrets, not the names.
- Stay inside this repository. Never open, list or search a folder or a file on his laptop whose name says it is not for you. He keeps one on purpose.
 
## Working with Eduardo
 
- Plain, simple English. Short steps.
- Check current documentation before you rely on what you remember about rsync, OpenSSH or a library. Say when a fact was read and where.
- When he asks for something you think is a bad idea, say why once, then ask again before you do it.
- Tell him every choice you make that he did not make himself.
- Do not add steps, options or files that the finished product does not need.
- A new command that changes something on disk does nothing by default and prints its plan. The flag that makes it act is `--no-dry-run`, as in every tool of his. `run-once --dry-run` is different and stays: it hands rsync's own option through.
 