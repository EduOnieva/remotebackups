"use strict";

const $ = (id) => document.getElementById(id);
const STATUS_INTERVAL_MS = 5000;
const RUNS_INTERVAL_MS = 15000;
const RUNS_PER_PAGE = 10;
const TRUENAS_INTERVAL_MS = 60000;
// The log panel keeps this many lines in the DOM; a big rsync run prints far more
const MAX_LOG_LINES = 2000;
const LOG_TAIL_BYTES = 262144;
const CONFIG_INVALID = "configuration is invalid: ";

let selectedRun = null;
let liveRun = null;
let stream = null;
let runs = [];
// The Runs table shows one page of the history; page 0 holds the newest
let runsPage = 0;
let runsTotal = 0;
let statusTimer = null;
let truenasLoaded = false;
let pendingLines = [];
let flushTimer = null;
let hiddenLines = 0;
let tailOnly = false;
// Following is inferred from the scroll position, like most log viewers: at the bottom new
// lines keep the view pinned there, scrolled up they count into the "jump to bottom" pill
let following = true;
let unseenLines = 0;
// Counts what the log panel was reset for, so an answer that comes in after another run was
// picked is dropped instead of being added to that run's log
let logShown = 0;
// A run you clicked stays on screen when another run starts; the page follows a new run only
// while it shows the latest one or a run started from here
let pinned = false;
let knownCurrent = null;
let folderList = [];
let isRunning = false;
let schedulePaused = false;
// False when the instance is locked against deleting (ALLOW_DELETE=false in its environment)
let instanceDeletes = true;
// The --delete and --dry-run toggles beside Run: they apply to the next run and are consumed
// by it, so a --delete never lingers for the run after
const runFlags = { delete: false, dry_run: false };
// More buttons for a folder's row; settings.js adds Edit and Remove when the page may change
// config.yaml. Each is called with the folder and the cell that holds the row's buttons
const folderRowExtras = [];

async function api(path, options = {}) {
  const answer = await request(path, options);
  return answer && answer.body;
}

// The same call with its headers kept, for the one answer whose total is in a header
async function request(path, options = {}) {
  const response = await fetch(path, { headers: { "Content-Type": "application/json" }, ...options });
  if (response.status === 204) return null;
  // The login is gone: the front page sends you on, to the provider or to the token's page
  if (response.status === 401) { location.href = "/"; throw new Error("login required"); }
  const json = response.headers.get("content-type")?.includes("json");
  const body = json ? await response.json() : await response.text();
  if (!response.ok) {
    // A proxy in front answers a stopped container with its own HTML page; only the app's
    // JSON errors carry a message worth showing
    const error = new Error(json && body?.detail ? body.detail : `${response.status} ${response.statusText}`);
    error.status = response.status;
    error.body = json ? body : null;
    // A broken config.yaml: the banner says it once, instead of a toast from every card
    error.configInvalid = response.status === 503 && error.message.startsWith(CONFIG_INVALID);
    if (error.configInvalid) showConfigError(error.message);
    throw error;
  }
  return { body, headers: response.headers };
}

function showConfigError(message) {
  const banner = $("config-error");
  banner.textContent = message ? `${message}. Fix config.yaml; the page recovers on its own.` : "";
  banner.hidden = !message;
}

function report(e) {
  if (!e.configInvalid) toast(e.message, true);
}

function toast(message, bad = false) {
  const el = $("toast");
  el.textContent = message;
  el.className = bad ? "bad" : "";
  el.hidden = false;
  clearTimeout(el._timer);
  el._timer = setTimeout(() => { el.hidden = true; }, 4000);
}

// Date formatting follows ui.locale and ui.clock from the configuration (status response)
let dateLocale;
let hour12 = false;
function fmtTime(iso, withSeconds = true) {
  if (!iso) return "–";
  // hourCycle rather than hour12: Chrome renders midnight as 24:00 with hour12:false
  const options = { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: hour12 ? "h12" : "h23" };
  if (withSeconds) options.second = "2-digit";
  try {
    return new Intl.DateTimeFormat(dateLocale, options).format(new Date(iso));
  } catch {
    return new Intl.DateTimeFormat(undefined, options).format(new Date(iso));
  }
}
function fmtDate(iso) {
  if (!iso) return "–";
  const options = { year: "numeric", month: "2-digit", day: "2-digit" };
  try {
    return new Intl.DateTimeFormat(dateLocale, options).format(new Date(iso));
  } catch {
    return new Intl.DateTimeFormat(undefined, options).format(new Date(iso));
  }
}
// "in 2 days" / "5 min ago" in the configured locale; the exact time goes in a tooltip
function fmtRelative(iso) {
  const seconds = Math.round((new Date(iso) - Date.now()) / 1000);
  const abs = Math.abs(seconds);
  const [value, unit] = abs < 60 ? [seconds, "second"]
    : abs < 3600 ? [Math.round(seconds / 60), "minute"]
    : abs < 86400 ? [Math.round(seconds / 3600), "hour"]
    : [Math.round(seconds / 86400), "day"];
  try {
    return new Intl.RelativeTimeFormat(dateLocale, { numeric: "auto" }).format(value, unit);
  } catch {
    return new Intl.RelativeTimeFormat(undefined, { numeric: "auto" }).format(value, unit);
  }
}
const fmtDuration = (s) => {
  if (s == null) return "–";
  const total = Math.round(s);
  const h = Math.floor(total / 3600), m = Math.floor((total % 3600) / 60), sec = total % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${sec}s` : `${sec}s`;
};
const fmtBytes = (n) => {
  if (!n) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  // Decimal units, like `df -H` and the disk labels; 1024 here labelled TiB as TB
  const i = Math.min(units.length - 1, Math.floor(Math.log(n) / Math.log(1000)));
  return `${(n / 1000 ** i).toFixed(i ? 1 : 0)} ${units[i]}`;
};
const label = (outcome) => {
  const words = outcome.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
};
// The flags as the toggles spell them, so a row reads like the run that was started. A
// one-folder run also names its folder, so one started from a folder's row stays recognisable
const runKind = (r) => `${r.trigger}${r.delete ? " --delete" : ""}${r.dry_run ? " --dry-run" : ""}${r.folders_total === 1 ? ` · ${r.folder_names[0]}` : ""}`;
// The file name in the title is the download link: a hint that the full log is one click away
function setLogTitle(runId, startedAt, live = false) {
  const title = $("log-title");
  title.textContent = runId ? `Log · ${fmtTime(startedAt)}${live ? " (live)" : ""} · ` : "Log";
  if (!runId) return;
  const link = document.createElement("a");
  link.href = `/api/runs/${runId}/log/download`;
  link.download = "";
  link.title = "Download the full log";
  // The file name wraps mid-id on a phone; one word does the same job there
  const name = document.createElement("span");
  name.className = "wide-only";
  name.textContent = `${runId}.log`;
  const short = document.createElement("span");
  short.className = "phone-only";
  short.textContent = "download";
  link.append(name, short);
  title.appendChild(link);
}

function renderStatus(s) {
  // Runs and the log title may have rendered before this first answer brought the configured
  // locale; redo them once so the page does not show two date formats until the next refresh
  const formatChanged = dateLocale !== (s.locale || undefined) || hour12 !== (s.clock === "12h");
  dateLocale = s.locale || undefined;
  hour12 = s.clock === "12h";
  if (formatChanged) {
    renderRuns();
    const shown = runs.find((r) => r.id === selectedRun);
    if (shown) setLogTitle(shown.id, shown.started_at, liveRun === shown.id);
  }
  const running = s.state !== "idle";
  const current = s.current_run;
  // The pause switches lock during a run, since a toggle could only apply to the next one
  if (running !== isRunning) { isRunning = running; renderFolders(); }
  const stateEl = $("state");
  stateEl.textContent = running ? (s.state === "cancelling" ? "Stopping…" : "Running") : (s.last_run ? label(s.last_run.outcome) : "No run yet");
  stateEl.className = `big state-${running ? s.state : (s.last_run?.outcome || "idle")}`;
  renderProgress(current);
  renderLastRun(s.last_run, running);
  const next = $("next-run");
  schedulePaused = s.schedule_paused;
  const when = s.next_run_at ? `${fmtRelative(s.next_run_at)} · ${fmtTime(s.next_run_at, false)}` : "";
  const skipped = s.next_run_at ? `${fmtTime(s.next_run_at, false)} (${fmtRelative(s.next_run_at)})` : "the next run";
  next.textContent = !s.schedule ? "schedule disabled"
    : s.schedule_paused ? `paused · will skip ${skipped}`
    : (when || "computing…");
  next.className = s.schedule_paused ? "warn-text" : "";
  next.title = s.schedule ? `cron: ${s.schedule}` : "";
  const pauseButton = $("schedule-pause");
  pauseButton.hidden = !s.schedule;
  pauseButton.textContent = s.schedule_paused ? "Resume schedule" : "Pause schedule";
  pauseButton.title = s.schedule_paused ? "Scheduled runs happen again"
    : "Skip scheduled runs until the container restarts; manual runs still work";
  $("run").disabled = running;
  // A locked instance has no --delete to offer: no toggle, and one line in the Folders card
  if (instanceDeletes !== s.allow_delete) {
    instanceDeletes = s.allow_delete;
    if (!instanceDeletes) runFlags.delete = false;
    renderFolders();
  }
  $("opt-delete").hidden = !instanceDeletes;
  renderFlags(running ? current : null);
  $("stop").hidden = !running;
  $("stop").disabled = s.state === "cancelling";

  renderRemote(s.remote);
  // Only with a login set up: who is in, and the way out
  $("who").hidden = $("sign-out").hidden = !s.signed_in;
  if (s.signed_in) $("who").textContent = s.signed_in.name || s.signed_in.via;
  $("notify-test").hidden = !s.notify;
  $("truenas-card").hidden = !s.truenas_enabled;
  // The page-load fetch runs before status reveals TrueNAS is on; fetch now instead of in 60 s
  if (s.truenas_enabled && !truenasLoaded) loadTrueNAS();

  if (current && liveRun !== current.id) {
    if (!pinned) follow(current.id, current.started_at);
    else if (knownCurrent !== current.id) toast(`Run ${current.id} started · select it in Runs to follow`);
  }
  if (current && liveRun === current.id) loadRunDetail(current.id);
  // A run that starts brings the first page back only while the page follows new runs; a
  // person who paged back to read an old run stays where they are
  if (current && knownCurrent !== current.id) { knownCurrent = current.id; if (!pinned) runsPage = 0; loadRuns(); }
  if (!current && knownCurrent) { knownCurrent = null; liveRun = null; loadRuns(); }
}

function renderProgress(current) {
  // The rows only exist while a run is active; dashes in an idle card say nothing
  for (const id of ["row-trigger", "row-progress", "row-elapsed", "progress-bar"]) $(id).hidden = !current;
  if (!current) return;
  const done = current.folders_ok + current.folders_warned + current.folders_failed;
  $("trigger").textContent = runKind(current);
  $("progress").textContent = `${done} of ${current.folders_total} folders${current.current_folder ? ` · ${current.current_folder}` : ""}`;
  $("elapsed").textContent = fmtDuration((Date.now() - new Date(current.started_at)) / 1000);
  const bar = $("progress-bar");
  bar.className = "bar progress-fill";
  bar.firstElementChild.style.width = `${current.folders_total ? (done / current.folders_total) * 100 : 0}%`;
}

function renderLastRun(last, running) {
  const dd = $("last-run");
  dd.textContent = "";
  if (!last) { dd.textContent = "–"; return; }
  // When and how long; the full numbers are one click away in Runs. Idle, the header
  // already carries the outcome; during a run it belongs here
  const parts = [`${fmtTime(last.finished_at, false)} (${fmtDuration(last.duration_s)})`];
  if (running) parts.push(label(last.outcome));
  dd.append(parts.join(" · "));
  if (last.folders_failed) {
    const failed = document.createElement("span");
    failed.className = "bad";
    failed.textContent = ` · ${last.folders_failed} failed`;
    dd.appendChild(failed);
  }
  if (last.folders_warned) {
    const warned = document.createElement("span");
    warned.className = "warn-text";
    warned.textContent = ` · ${last.folders_warned} with a warning`;
    dd.appendChild(warned);
  }
}

const HOST_KEY_LABEL = { tofu: "trust on first use", strict: "strict host key", insecure: "host key unverified" };

function renderRemote(remote) {
  const ok = remote.ok;
  $("remote-ok").textContent = ok == null ? "checking…" : ok ? "yes" : "no";
  $("remote-ok").className = ok == null ? "" : ok ? "ok" : "bad";
  const checked = $("remote-checked");
  // No check during the tool's own run: a key limited by rrsync would answer a wrong "no"
  // while the transfer holds its lock, and the run itself shows whether the destination answers
  checked.textContent = isRunning ? "not during a run" : remote.checked_at ? fmtRelative(remote.checked_at) : "–";
  checked.title = remote.checked_at ? `Last checked ${fmtTime(remote.checked_at)}` : "";
  const button = $("check-remote");
  button.disabled = isRunning;
  button.title = isRunning ? "No check while a run is going" : "";
  // A failure says why; a success only when it has more to say than "ok"
  $("remote-message").textContent = ok === false || (ok && remote.message !== "ok") ? remote.message : "";
  const details = $("remote-details");
  details.textContent = "";
  const parts = [];
  if (remote.port !== 22) parts.push(`port ${remote.port}`);
  parts.push(remote.auth === "password" ? "password auth" : "key auth");
  details.append(parts.join(" · ") + " · ");
  const policy = document.createElement("span");
  if (remote.host_key_policy === "insecure") policy.className = "warn-text";
  policy.textContent = HOST_KEY_LABEL[remote.host_key_policy] || remote.host_key_policy;
  details.appendChild(policy);
}

async function setSchedulePaused(paused) {
  try {
    await api("/api/schedule", { method: "PUT", body: JSON.stringify({ paused }) });
    toast(paused ? "Schedule paused until the container restarts" : "Schedule resumed");
  } catch (e) { report(e); }
  await loadStatus();
}

async function checkRemote() {
  const button = $("check-remote");
  button.disabled = true;
  button.textContent = "Checking…";
  try { renderRemote(await api("/api/remote/check", { method: "POST" })); }
  catch (e) { report(e); }
  finally { button.disabled = isRunning; button.textContent = "Check now"; }
}

async function sendTestMessage() {
  const button = $("notify-test");
  button.disabled = true;
  try {
    await api("/api/notify/test", { method: "POST" });
    toast("Test message sent");
  } catch (e) { report(e); }
  finally { button.disabled = false; }
}

async function loadStatus() {
  try {
    renderStatus(await api("/api/status"));
    showConfigError("");
  } catch (e) {
    if (!e.configInvalid) toast(`Status unavailable: ${e.message}`, true);
  }
}

// Table cells are built from text nodes, never markup, so a value from the config or the
// API can only ever be displayed
function cell(text, cls = "") {
  const td = document.createElement("td");
  td.textContent = text;
  if (cls) td.className = cls;
  return td;
}

function renderRuns() {
  const body = $("runs").querySelector("tbody");
  body.innerHTML = "";
  for (const r of runs) {
    const tr = document.createElement("tr");
    tr.dataset.id = r.id;
    if (r.id === selectedRun) tr.classList.add("selected");
    // "15/16" in red says it: the failed folder is the one missing from the count. A folder
    // with a warning was copied, so it counts, and amber says to look at its note
    const folders = cell(
      `${r.folders_ok + r.folders_warned}/${r.folders_total}`,
      r.folders_failed ? "num bad" : r.folders_warned ? "num warn-text" : "num",
    );
    if (r.folders_warned) folders.title = `${r.folders_warned} with a warning: files vanished while they were copied`;
    tr.append(
      cell(fmtTime(r.started_at)),
      cell(runKind(r)),
      cell(label(r.outcome), `state-${r.outcome}`),
      cell(fmtDuration(r.duration_s), "num"),
      folders,
      cell(r.files_transferred, "wide-only num"),
      cell(fmtBytes(r.bytes_sent), "wide-only num"),
    );
    tr.onclick = () => { pinned = true; showRun(r.id); };
    body.appendChild(tr);
  }
}

const FOLDER_STATUS_CLASS = { ok: "ok", warning: "warn-text", failed: "bad", running: "state-running", cancelled: "warn-text" };

// What happened to each folder of the selected run: the numbers the log buries in rsync output
function renderRunFolders(detail) {
  const wrap = $("run-folders-wrap");
  const body = $("run-folders").querySelector("tbody");
  body.innerHTML = "";
  for (const f of detail.folders) {
    const tr = document.createElement("tr");
    tr.append(
      cell(f.name),
      cell(f.status, `mid ${FOLDER_STATUS_CLASS[f.status] || "muted"}`),
      cell(fmtDuration(f.duration_s), "num"),
      cell(f.stats ? f.stats.files_transferred : "–", "wide-only num"),
      // In a dry run: what would be deleted. It is the number a mirror folder is watched for
      cell(f.stats ? f.stats.files_deleted : "–", "wide-only num"),
      cell(f.stats ? fmtBytes(f.stats.bytes_sent) : "–", "wide-only num"),
      cell(f.message || "", "note mid"),
    );
    body.appendChild(tr);
  }
  wrap.hidden = !detail.folders.length;
}

async function loadRunDetail(runId) {
  try {
    const detail = await api(`/api/runs/${runId}`);
    // The selection may have moved while the request was in flight
    if (runId === selectedRun) renderRunFolders(detail);
  } catch (e) { report(e); }
}

async function loadRuns() {
  try {
    const answer = await request(`/api/runs?limit=${RUNS_PER_PAGE}&offset=${runsPage * RUNS_PER_PAGE}`);
    runs = answer.body;
    runsTotal = Number(answer.headers.get("X-Total-Count")) || runs.length;
    // The history shrank under this page (old runs pruned, history cleared): show its last page
    const lastPage = Math.max(0, Math.ceil(runsTotal / RUNS_PER_PAGE) - 1);
    if (runsPage > lastPage) { runsPage = lastPage; return loadRuns(); }
    renderRuns();
    renderRunsPager();
    // On load, the most recent run's log is what people came to see
    if (!selectedRun && !liveRun && runs.length) showRun(runs[0].id);
  } catch (e) { report(e); }
}

function renderRunsPager() {
  $("runs-pager").hidden = runsTotal <= RUNS_PER_PAGE;
  const first = runsPage * RUNS_PER_PAGE + 1;
  $("runs-range").textContent = `${first}\u2013${first + runs.length - 1} of ${runsTotal}`;
  $("runs-newer").disabled = runsPage === 0;
  $("runs-older").disabled = first + runs.length - 1 >= runsTotal;
}

function turnRunsPage(step) {
  runsPage = Math.max(0, runsPage + step);
  loadRuns();
}

async function loadFolders() {
  try { folderList = await api("/api/folders"); renderFolders(); }
  catch (e) { report(e); }
}

// The note of a folder whose ownership is not the one for all folders: text, look and help
const OWNERSHIP_NOTES = {
  off: ["owners not kept", "muted", "This folder's own setting: in the backup its files belong to the destination's user"],
  preserve: ["owners kept", "muted", "This folder's own setting: its files keep their owners in the backup, which needs root at the destination"],
  "fake-super": ["owners kept", "muted", "This folder's own setting: owners are kept, using rsync's --fake-super option"],
};

function renderFolders() {
  const body = $("folders").querySelector("tbody");
  body.innerHTML = "";
  for (const f of folderList) {
    const tr = document.createElement("tr");
    // The verbs say what a click does; the paused chip carries the state. A folder the
    // file disables has no actions, and a paused one has to be resumed before it can run
    const actions = cell("", "row-actions");
    if (f.enabled) {
      const busy = isRunning ? "Wait for the run to finish" : "";
      if (!f.paused) {
        const what = f.mirror
          ? "Mirror this folder now: copy, and delete from the backup what is gone from the source"
          : "Back up this folder now, nothing else";
        const run = rowButton("Run", busy || what, isRunning);
        run.onclick = () => startRun([f.name]);
        actions.appendChild(run);
      }
      const pause = rowButton(
        f.paused ? "Resume" : "Pause",
        busy || (f.paused ? "Run this folder again" : "Skip this folder until the container restarts"),
        isRunning,
      );
      pause.onclick = () => setPaused(f.name, !f.paused);
      actions.appendChild(pause);
    }
    for (const extra of folderRowExtras) extra(f, actions);
    const chips = cell("", "chips mid");
    // On a phone the paths give way to the switch; they stay one long-press away
    const name = cell(f.name);
    name.title = `${f.source} \u2192 ${f.destination}`;
    tr.append(name, cell(f.source, "path wide-only"), cell(f.destination, "path wide-only"), chips, actions);
    tr.style.cursor = "default";
    const note = (text, cls, help) => {
      const chip = badge(text, cls);
      chip.title = help;
      chips.appendChild(chip);
    };
    if (!f.enabled) note("disabled", "muted", "No run copies this folder: it has enabled: false in config.yaml");
    if (f.paused) note("paused", "warn-text", "No run copies this folder until you resume it or the container restarts");
    if (!f.source_exists) note("source missing", "bad", "The source does not exist inside the container, so this folder cannot be copied: check its volume in the compose file");
    // Under the instance's lock no folder deletes; one line below says so instead of every row
    if (!f.allow_delete && instanceDeletes) note("no delete", "muted", "Nothing is deleted from this folder's backup, not even by a run with --delete: it has allow_delete: false in config.yaml");
    if (f.mirror) note("mirror", "warn-text", "Every run deletes from the backup what is gone from the source, the scheduled runs too");
    // What holds for all folders is said once, above them; a row speaks up only when it differs
    if (f.ownership_differs) note(...OWNERSHIP_NOTES[f.ownership]);
    body.appendChild(tr);
  }
  // A pause is forgotten at the next restart; say so where the switches are, and point at
  // the permanent switch, so a redeploy never surprises anyone
  $("folders-locked").hidden = instanceDeletes;
  // Off is the default and says nothing
  const ownership = folderList.find((f) => !f.ownership_differs)?.ownership ?? "off";
  $("folders-owners").hidden = ownership === "off";
  $("folders-owners").textContent = ownership === "fake-super"
    ? "Owners are kept, using rsync's --fake-super option."
    : "Owners are kept.";
  const paused = folderList.filter((f) => f.paused).length;
  const notice = $("folders-notice");
  notice.hidden = !paused;
  notice.textContent = paused
    ? `${paused} folder${paused > 1 ? "s" : ""} paused from here until the container restarts. To disable a folder for good, set enabled: false in config.yaml.`
    : "";
}

function rowButton(text, title, disabled) {
  const button = document.createElement("button");
  button.className = "ghost small";
  button.textContent = text;
  button.title = title;
  button.disabled = disabled;
  return button;
}

async function setPaused(name, paused) {
  try {
    await api(`/api/folders/${encodeURIComponent(name)}`, { method: "PUT", body: JSON.stringify({ paused }) });
    toast(paused ? `${name} paused until the container restarts` : `${name} runs again`);
  } catch (e) { report(e); }
  await loadFolders();
}

const MAX_ALERTS_SHOWN = 5;

function badge(text, cls) {
  const span = document.createElement("span");
  span.className = `badge ${cls}`;
  span.textContent = text;
  return span;
}

function renderPool(pool) {
  const div = document.createElement("div");
  div.className = "pool";
  const head = document.createElement("div");
  head.className = "pool-head";
  const name = document.createElement("strong");
  name.textContent = pool.alias;
  const health = badge(pool.status, pool.healthy ? "ok" : "bad");
  head.append(name, health);
  const bar = document.createElement("div");
  bar.className = `bar ${pool.used_pct >= 95 ? "bad-fill" : pool.used_pct >= 85 ? "warn-fill" : ""}`;
  const fill = document.createElement("span");
  fill.style.width = `${Math.min(100, pool.used_pct)}%`;
  bar.appendChild(fill);
  const detail = document.createElement("div");
  detail.className = "muted small";
  const free = pool.available == null ? "unknown" : fmtBytes(pool.available);
  let text = `${Math.round(pool.used_pct)}% used · ${free} free of ${fmtBytes(pool.size)}`;
  if (pool.scrub_ended_at) {
    const errors = pool.scrub_errors ? `${pool.scrub_errors} errors` : "no errors";
    text += ` · last scrub ${fmtDate(pool.scrub_ended_at)}, ${errors}`;
  }
  detail.textContent = text;
  div.append(head, bar, detail);
  return div;
}

function renderAlert(alert) {
  const div = document.createElement("div");
  div.className = "alert";
  const cls = alert.rank >= 4 ? "bad" : alert.rank >= 3 ? "warn-text" : "muted";
  const text = document.createElement("span");
  text.textContent = alert.text;
  // When it was raised matters less than what it says; keep it as a tooltip
  if (alert.since) text.title = `Since ${fmtTime(alert.since, false)}`;
  div.append(badge(alert.level, cls), text);
  return div;
}

async function loadTrueNAS() {
  if ($("truenas-card").hidden) return;
  truenasLoaded = true;
  try {
    const data = await api("/api/truenas");
    const pools = $("truenas-pools"), alerts = $("truenas-alerts"), error = $("truenas-error");
    pools.innerHTML = ""; alerts.innerHTML = "";
    error.textContent = data.error || "";
    error.hidden = !data.error;
    if (data.error) return;
    data.pools.forEach((pool) => pools.appendChild(renderPool(pool)));
    // No alerts is the normal state and says nothing; only alerts earn a line
    const active = data.alerts.filter((a) => !a.dismissed);
    active.slice(0, MAX_ALERTS_SHOWN).forEach((alert) => alerts.appendChild(renderAlert(alert)));
    if (active.length > MAX_ALERTS_SHOWN) {
      const more = document.createElement("div");
      more.className = "muted small";
      more.textContent = `and ${active.length - MAX_ALERTS_SHOWN} more`;
      alerts.appendChild(more);
    }
    $("truenas-asof").textContent = data.fetched_at ? `as of ${fmtTime(data.fetched_at)}` : "";
  } catch (e) { report(e); }
}

function appendLine(text) {
  // Lines are buffered and flushed a few times a second: one DOM update and one scroll per
  // batch instead of one per line, which is what made a busy run freeze the page
  pendingLines.push(text);
  if (!flushTimer) flushTimer = setTimeout(flushLines, 150);
}

function flushLines() {
  flushTimer = null;
  if (!pendingLines.length) return;
  const log = $("log");
  const fragment = document.createDocumentFragment();
  for (const text of pendingLines) {
    const span = document.createElement("span");
    span.textContent = text + "\n";
    if (text.includes("[ERROR]")) span.className = "err";
    else if (text.includes("[WARN]")) span.className = "warn";
    fragment.appendChild(span);
  }
  const added = pendingLines.length;
  pendingLines = [];
  log.appendChild(fragment);
  while (log.childElementCount > MAX_LOG_LINES) {
    log.removeChild(log.firstElementChild);
    hiddenLines++;
  }
  updateLogNotice();
  if (following) {
    log.scrollTop = log.scrollHeight;
  } else {
    unseenLines += added;
    updateJump();
  }
}

function updateJump() {
  const jump = $("jump");
  jump.hidden = following;
  jump.textContent = unseenLines ? `${unseenLines} new lines · jump to bottom` : "Jump to bottom";
}

function onLogScroll() {
  const log = $("log");
  following = log.scrollHeight - log.scrollTop - log.clientHeight < 8;
  if (following) unseenLines = 0;
  updateJump();
}

function resetLog(runId, startedAt, live = false) {
  logShown++;
  pendingLines = [];
  hiddenLines = 0;
  tailOnly = false;
  following = true;
  unseenLines = 0;
  $("log").textContent = "";
  $("run-folders-wrap").hidden = true;
  updateJump();
  setLogTitle(runId, startedAt, live);
  updateLogNotice();
}

function updateLogNotice() {
  // One sentence whether the cut came from fetching only the file's tail or from the
  // line cap of the panel; the title's file name is the link to the whole log
  const truncated = tailOnly || hiddenLines > 0;
  const visible = $("log").childElementCount;
  $("log-notice").textContent = truncated ? `Showing the last ${visible} lines · download the full log for more` : "";
  $("log-notice").hidden = !truncated;
}

function closeStream() {
  if (stream) { stream.close(); stream = null; }
}

async function follow(runId, startedAt) {
  closeStream();
  selectedRun = runId;
  liveRun = runId;
  pinned = false;
  resetLog(runId, startedAt, true);
  const shown = logShown;
  renderRuns();
  loadRunDetail(runId);
  // Only the tail of what is already written, then the stream from where the tail ended:
  // a page opened hours into a big run would otherwise replay every line through the browser
  let start = 0;
  try {
    const response = await fetch(`/api/runs/${runId}/log?tail=${LOG_TAIL_BYTES}`);
    if (!response.ok) throw new Error(await response.text());
    const text = await response.text();
    if (shown !== logShown) return;
    tailOnly = Number(response.headers.get("X-Log-Start")) > 0;
    start = Number(response.headers.get("X-Log-Offset"));
    text.split("\n").filter((l, i, a) => l || i < a.length - 1).forEach(appendLine);
    flushLines();
  } catch (e) { report(e); }
  if (shown !== logShown) return;
  stream = new EventSource(`/api/runs/${runId}/log/stream?start=${start}`);
  stream.addEventListener("line", (e) => appendLine(e.data));
  stream.addEventListener("end", () => { closeStream(); flushLines(); setLogTitle(runId, startedAt); loadRunDetail(runId); loadRuns(); loadStatus(); });
  stream.onerror = () => { /* the browser reconnects with Last-Event-ID on its own */ };
}

async function showRun(runId) {
  const run = runs.find((r) => r.id === runId);
  // Selecting the run in progress means following it live, not reading a snapshot
  if (run && run.outcome === "running") { follow(runId, run.started_at); return; }
  closeStream();
  selectedRun = runId;
  renderRuns();
  resetLog(runId, run ? run.started_at : null);
  const shown = logShown;
  loadRunDetail(runId);
  try {
    // Only the end of a finished log is shown; the full file is one click away
    const response = await fetch(`/api/runs/${runId}/log?tail=${LOG_TAIL_BYTES}`);
    if (!response.ok) throw new Error(await response.text());
    const text = await response.text();
    if (shown !== logShown) return;
    tailOnly = Number(response.headers.get("X-Log-Start")) > 0;
    text.split("\n").filter((l, i, a) => l || i < a.length - 1).forEach(appendLine);
    flushLines();
  } catch (e) { report(e); }
}

function flagList() {
  return Object.keys(runFlags).filter((k) => runFlags[k]).map((k) => `--${k.replace("_", "-")}`);
}

function setFlag(name, on) {
  runFlags[name] = on;
  renderFlags(null);
}

// While a run is active the toggles show that run's flags and are locked, so a reload
// mid-run does not read as "off"; afterwards they are the choice for the next run again
function renderFlags(current) {
  const shown = current ? { delete: current.delete, dry_run: current.dry_run } : runFlags;
  for (const name of ["delete", "dry_run"]) {
    const button = $(`opt-${name.replace("_", "-")}`);
    button.setAttribute("aria-pressed", String(shown[name]));
    button.disabled = Boolean(current);
  }
  const flags = flagList();
  $("run").title = flags.length ? `Back up every enabled folder now with ${flags.join(" ")}` : "Back up every enabled folder now";
}

async function startRun(folders = null) {
  const { delete: withDelete, dry_run: dryRun } = runFlags;
  // A dry run deletes nothing, so only a real --delete asks
  if (withDelete && !dryRun && !confirm("Run with --delete? Files removed locally will be deleted from the backup.")) return;
  try {
    const body = { delete: withDelete, dry_run: dryRun };
    if (folders) body.folders = folders;
    const result = await api("/api/runs", { method: "POST", body: JSON.stringify(body) });
    const flags = flagList();
    toast(`${dryRun ? "Dry run" : "Run"} ${result.run_id} started${flags.length ? ` · ${flags.join(" ")}` : ""}${folders ? ` · ${folders.join(", ")}` : ""}`);
    runFlags.delete = runFlags.dry_run = false;
    pinned = false;
    await loadStatus();
  } catch (e) { report(e); }
}

async function stopRun() {
  if (!confirm("Stop the running backup? rsync will resume from where it left off next time.")) return;
  try { await api("/api/runs/current/cancel", { method: "POST" }); toast("Stopping…"); await loadStatus(); }
  catch (e) { report(e); }
}

async function clearHistory() {
  if (!confirm("Delete all run records and logs?")) return;
  try { await api("/api/runs", { method: "DELETE" }); selectedRun = null; runsPage = 0; resetLog(null); await loadRuns(); await loadStatus(); }
  catch (e) { report(e); }
}

async function signOut() {
  try { await api("/logout", { method: "POST" }); location.href = "/login"; }
  catch (e) { report(e); }
}

$("sign-out").onclick = signOut;
$("run").onclick = () => startRun();
$("opt-delete").onclick = () => setFlag("delete", !runFlags.delete);
$("opt-dry-run").onclick = () => setFlag("dry_run", !runFlags.dry_run);
$("stop").onclick = stopRun;
$("check-remote").onclick = checkRemote;
$("notify-test").onclick = sendTestMessage;
$("schedule-pause").onclick = () => setSchedulePaused(!schedulePaused);
$("log").addEventListener("scroll", onLogScroll);
$("jump").onclick = () => { $("log").scrollTop = $("log").scrollHeight; };
$("runs-newer").onclick = () => turnRunsPage(-1);
$("runs-older").onclick = () => turnRunsPage(1);
// The button sits inside a <summary>; without preventDefault the click would also fold the card
$("clear").onclick = (e) => { e.preventDefault(); clearHistory(); };

// Cards start folded; which ones you unfold is a per-browser preference kept in localStorage.
// The Folders Details fold under the log is not remembered: it starts closed on every load
for (const card of document.querySelectorAll("details.card")) {
  const key = `remotebackups.open.${card.id}`;
  try { card.open = localStorage.getItem(key) === "1"; } catch { /* storage unavailable */ }
  card.addEventListener("toggle", () => {
    try { localStorage.setItem(key, card.open ? "1" : "0"); } catch { /* storage unavailable */ }
  });
}

loadStatus(); loadRuns(); loadFolders(); loadTrueNAS();
statusTimer = setInterval(loadStatus, STATUS_INTERVAL_MS);
setInterval(loadRuns, RUNS_INTERVAL_MS);
setInterval(loadTrueNAS, TRUENAS_INTERVAL_MS);
