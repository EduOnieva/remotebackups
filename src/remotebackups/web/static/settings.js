"use strict";

// The settings of config.yaml, edited from the page. Loaded only when WEB_EDIT_CONFIG is on;
// it builds on app.js (its $, api, toast, loadFolders, loadStatus, rowButton, isRunning and
// folderRowExtras). Two rules keep a file that is also edited by hand safe. A save names the
// file it was loaded from, so one that changed meanwhile is never written over. And a save
// changes only the fields a person touched: every other key goes back as it was loaded.

let settings = null;       // { base, values, environment } as the API gave it last; null: not loaded
let loadError = "";        // why it is not loaded
let editedFolder = null;   // the name of the entry in the dialog; null while adding one

const NEW_FOLDER = { source: "", destination: "", name: "", excludes: [], extra_options: [], ownership: null, allow_delete: true, mirror: false, enabled: true };
const NOT_LOADED = "The settings were not loaded, so nothing can be changed from here. Once that is mended, close this card and open it again.";
const CHANGED = "config.yaml changed since this was loaded, so nothing was saved. The fields you changed here are kept and the others now show the file as it is: save again.";

function getKey(object, dotted) {
  return dotted.split(".").reduce((value, part) => (value == null ? value : value[part]), object);
}

function setKey(object, dotted, value) {
  const parts = dotted.split(".");
  const last = parts.pop();
  parts.reduce((holder, part) => (holder[part] ??= {}), object)[last] = value;
}

// Every field says which key it holds (data-key) and how its text becomes that key's value
// (data-kind). Pool names are split at "=", the one sign a pool's name cannot hold
function show(field, value) {
  const kind = field.dataset.kind;
  if (kind === "bool") field.checked = Boolean(value);
  else if (kind === "list") field.value = (value || []).join("\n");
  else if (kind === "map") field.value = Object.entries(value || {}).map(([k, v]) => `${k} = ${v}`).join("\n");
  else field.value = value ?? "";
}

function valueOf(field) {
  const kind = field.dataset.kind;
  const text = field.value.trim();
  if (kind === "bool") return field.checked;
  if (kind === "list") return field.value.split("\n").map((line) => line.trim()).filter(Boolean);
  if (kind === "map") {
    const map = {};
    for (const line of field.value.split("\n").map((l) => l.trim()).filter(Boolean)) {
      const at = line.indexOf("=");
      // A line without "=" goes on with nothing for a value, so the check names that line
      map[at < 0 ? line : line.slice(0, at).trim()] = at < 0 ? null : line.slice(at + 1).trim();
    }
    return map;
  }
  if (kind === "int" || kind === "int-or-null") return text === "" ? null : Number(text);
  if (kind === "text-or-null") return text === "" ? null : text;
  return text;
}

// With keepTouched the fields a person changed stay as typed; the others follow the file
function fill(root, values, keepTouched = false) {
  for (const field of root.querySelectorAll("[data-key]")) {
    if (keepTouched && field.dataset.touched) continue;
    delete field.dataset.touched;
    show(field, getKey(values, field.dataset.key));
  }
}

// Only what was touched is written. So a key that was changed by hand meanwhile is not put
// back, and a value that would not survive the trip through a text field is left alone
function withEdits(root, values) {
  for (const field of root.querySelectorAll("[data-key]")) {
    if (field.dataset.touched) setKey(values, field.dataset.key, valueOf(field));
  }
  return values;
}

function touch(event) {
  if (event.target.dataset.key) event.target.dataset.touched = "1";
}

function showProblems(list, problems) {
  list.textContent = "";
  for (const problem of problems) {
    const item = document.createElement("li");
    item.textContent = problem;
    list.appendChild(item);
  }
  list.hidden = !problems.length;
}

function renderEnvironment() {
  const list = $("settings-environment");
  list.textContent = "";
  for (const [variable, value] of Object.entries(settings.environment)) {
    const row = document.createElement("div");
    const name = document.createElement("dt");
    name.textContent = variable;
    const shown = document.createElement("dd");
    shown.textContent = String(value);
    row.append(name, shown);
    list.appendChild(row);
  }
}

function usable(yes) {
  for (const part of $("settings-form").querySelectorAll("fieldset, button")) part.disabled = !yes;
}

function adopt(state, keepTouched) {
  settings = state;
  fill($("settings-form"), settings.values, keepTouched);
  renderEnvironment();
  usable(true);
}

// Read the file again. False when it cannot be shown as settings: config.yaml is invalid and
// has to be mended by hand, or the call failed. Then the form is greyed and says why
async function loadSettings() {
  const hadFailed = Boolean(loadError);
  try {
    adopt(await api("/api/settings"), true);
  } catch (e) {
    settings = null;
    loadError = e.message;
    usable(false);
    showProblems($("settings-problems"), [loadError, NOT_LOADED]);
    return false;
  }
  loadError = "";
  if (hadFailed) showProblems($("settings-problems"), []);
  return true;
}

// One save for everything: the whole document, with the fingerprint it was loaded with.
// 200 gives the new state; 409 says the file changed meanwhile; 422 has the lines the start
// would print. Nothing is written unless it is 200
async function putSettings(values) {
  try {
    const body = JSON.stringify({ base: settings.base, values });
    return { status: 200, body: await api("/api/settings", { method: "PUT", body }) };
  } catch (e) {
    return { status: e.status || 0, body: e.body || {}, message: e.message };
  }
}

function problemsOf(answer) {
  return answer.status === 422 && answer.body.problems ? answer.body.problems : [answer.message];
}

function saved(state, what) {
  adopt(state, true);
  toast(isRunning
    ? `${what} saved. The run that is going keeps its settings; this counts from the next run.`
    : `${what} saved. It counts from the next run.`);
  loadFolders(); loadStatus();
}

async function saveGeneral(event) {
  event.preventDefault();
  if (!settings) return;
  const list = $("settings-problems");
  const form = $("settings-form");
  showProblems(list, []);
  // For text that is no number a number field hands over "", which would read as "left empty"
  const unread = [...form.querySelectorAll("input")].filter((field) => field.validity.badInput);
  if (unread.length) { showProblems(list, unread.map((field) => `${field.dataset.key}: is not a number`)); return; }
  const values = withEdits(form, structuredClone(settings.values));
  // Greyed until the answer is in, and the file read again after a refusal: a second click
  // in between would be a save from a form that is behind the file, and what was typed in
  // between would be neither saved nor kept
  usable(false);
  try {
    const answer = await putSettings(values);
    if (answer.status === 200) {
      fill(form, answer.body.values);
      saved(answer.body, "Settings");
    } else if (answer.status === 409) {
      if (await loadSettings()) showProblems(list, [CHANGED]);
    } else {
      showProblems(list, problemsOf(answer));
    }
  } finally {
    usable(Boolean(settings));
  }
}

async function openFolder(name) {
  if (!(await loadSettings())) { toast(loadError, true); return; }
  const entry = name == null ? NEW_FOLDER : settings.values.folders.find((f) => f.name === name);
  if (!entry) { toast(`Folder ${name} is no longer in config.yaml`, true); loadFolders(); return; }
  editedFolder = name;
  $("folder-dialog-title").textContent = name == null ? "Add a folder" : `Folder ${name}`;
  fill($("folder-form"), entry);
  showProblems($("folder-problems"), []);
  $("folder-save").disabled = false;
  $("folder-dialog").showModal();
}

function folderGone() {
  $("folder-dialog").close();
  toast(`Folder ${editedFolder} is no longer in config.yaml, so nothing was saved`, true);
  loadFolders();
}

async function saveFolder(event) {
  event.preventDefault();
  if (!settings) return;
  const list = $("folder-problems");
  const button = $("folder-save");
  const form = $("folder-form");
  showProblems(list, []);
  button.disabled = true;
  try {
    const folders = structuredClone(settings.values.folders);
    const at = editedFolder == null ? folders.length : folders.findIndex((f) => f.name === editedFolder);
    if (at < 0) { folderGone(); return; }
    folders[at] = withEdits(form, structuredClone(at < folders.length ? folders[at] : NEW_FOLDER));
    const answer = await putSettings({ ...settings.values, folders });
    if (answer.status === 200) {
      $("folder-dialog").close();
      saved(answer.body, editedFolder == null ? "Folder" : `Folder ${editedFolder}`);
    } else if (answer.status === 409) {
      if (!(await loadSettings())) { showProblems(list, [loadError]); return; }
      const now = editedFolder == null ? null : settings.values.folders.find((f) => f.name === editedFolder);
      if (editedFolder != null && !now) { folderGone(); return; }
      if (now) fill(form, now, true);
      showProblems(list, [CHANGED]);
    } else {
      showProblems(list, problemsOf(answer));
    }
  } finally {
    button.disabled = !settings;
  }
}

async function removeFolder(name) {
  if (!(await loadSettings())) { toast(loadError, true); return; }
  // Said before anything is removed: the entry goes, the backup does not
  const question = `Remove the entry "${name}" from config.yaml?\n\nOnly the entry is removed: runs no longer copy this folder. The copy on the destination stays as it is; nothing is deleted there.`;
  if (!confirm(question)) return;
  const folders = settings.values.folders.filter((f) => f.name !== name);
  const answer = await putSettings({ ...settings.values, folders });
  if (answer.status === 200) { saved(answer.body, `Entry ${name} removed and`); return; }
  if (answer.status === 409) {
    toast("config.yaml changed just now, so nothing was removed. Try again.", true);
    await loadSettings();
    loadFolders();
    return;
  }
  toast(`Not removed: ${problemsOf(answer).join("; ")}`, true);
}

folderRowExtras.push((folder, actions) => {
  const edit = rowButton("Edit", "Change this entry of config.yaml", false);
  edit.onclick = () => openFolder(folder.name);
  const remove = rowButton("Remove", "Remove this entry from config.yaml; the copy on the destination stays", false);
  remove.onclick = () => removeFolder(folder.name);
  actions.append(edit, remove);
});

$("settings-form").addEventListener("submit", saveGeneral);
$("settings-form").addEventListener("input", touch);
$("folder-form").addEventListener("submit", saveFolder);
$("folder-form").addEventListener("input", touch);
$("folder-cancel").onclick = () => $("folder-dialog").close();
// The button sits inside a <summary>; without preventDefault the click would also fold the card
$("folder-add").onclick = (event) => { event.preventDefault(); openFolder(null); };
// Nothing to change before the file is read; and it is read when the card is opened, so the
// page does not ask for the settings on every visit
usable(false);
$("settings-card").addEventListener("toggle", () => { if ($("settings-card").open) loadSettings(); });
if ($("settings-card").open) loadSettings();
