"use strict";

const element = id => document.getElementById(id);
const inventory = "/api/equipment";
const equipmentForm = element("equipment-form");
const searchForm = element("search-form");
const historyLookup = element("history-lookup");
const historyForm = element("maintenance-form");
const field = (form, name) => form.elements.namedItem(name);
let editing = null;
let historyFor = null;
let searchVersion = 0;

function feedback(message, failed = false) {
  element("feedback").textContent = message;
  element("feedback").dataset.error = String(failed);
}

async function request(path, method = "GET", body) {
  const options = {method};
  if (body !== undefined) {
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  if (response.status === 204) return null;
  const value = await response.json();
  if (!response.ok) throw new Error(value.error?.message || "The request failed.");
  return value;
}

async function handle(action) {
  try {
    await action();
  } catch (error) {
    feedback(error.message || "The request failed.", true);
  }
}

function action(label, callback) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary";
  button.textContent = label;
  button.addEventListener("click", () => handle(callback));
  return button;
}

function node(tag, value) {
  const result = document.createElement(tag);
  result.textContent = value;
  return result;
}

function renderInventory(items) {
  const rows = document.createDocumentFragment();
  for (const item of items) {
    const row = document.createElement("tr");
    const detail = document.createElement("td");
    detail.append(node("div", item.name), node("div", item.description || ""));
    const status = node("td", item.status);
    const actionsCell = document.createElement("td");
    const actions = document.createElement("div");
    actions.className = "actions";
    actions.append(
      action("Edit", () => edit(item)),
      action("History", () => showHistory(String(item.id), true)),
      action("Delete", () => remove(item)),
    );
    row.append(detail, status, actionsCell);
    actionsCell.append(actions);
    rows.append(row);
  }
  if (!items.length) {
    const row = document.createElement("tr");
    const cell = node("td", "No equipment matches.");
    cell.colSpan = 3;
    row.append(cell);
    rows.append(row);
  }
  element("rows").replaceChildren(rows);
}

async function list() {
  const params = new URLSearchParams();
  const query = field(searchForm, "q").value;
  const status = field(searchForm, "status").value;
  if (query) params.set("q", query);
  if (status) params.set("status", status);
  const version = ++searchVersion;
  const started = performance.now();
  const rows = await request(params.size ? inventory + "?" + params : inventory);
  if (version !== searchVersion) return;
  renderInventory(rows);
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (version !== searchVersion) return;
    document.dispatchEvent(new CustomEvent("inventory-rendered", {
      detail: {durationMs: performance.now() - started, count: rows.length, query, status},
    }));
  }));
}

async function refresh() {
  await list();
  const stats = await request("/api/dashboard/stats");
  element("total").textContent = stats.total_non_deleted;
  element("active").textContent = stats.counts_by_status.ACTIVE;
  element("maintenance-count").textContent = stats.maintenance_count;
  element("decommissioned").textContent = stats.counts_by_status.DECOMMISSIONED;
}

function resetEdit() {
  editing = null;
  equipmentForm.reset();
  element("form-heading").textContent = "Register equipment";
  element("save").textContent = "Register";
  element("cancel").hidden = true;
}

function edit(item) {
  editing = item.id;
  for (const name of ["name", "description", "status"]) {
    field(equipmentForm, name).value = item[name];
  }
  element("form-heading").textContent = "Edit equipment";
  element("save").textContent = "Save changes";
  element("cancel").hidden = false;
  field(equipmentForm, "name").focus();
}

async function remove(item) {
  if (!window.confirm(`Delete ${item.name} from the inventory? Maintenance history is kept.`)) return;
  await request(`${inventory}/${item.id}`, "DELETE", {confirm: true});
  if (editing === item.id) resetEdit();
  if (historyFor === String(item.id)) await showHistory(historyFor, false);
  await refresh();
  feedback("Equipment deleted.");
}

async function showHistory(id, allowAppend) {
  const history = await request(`${inventory}/${id}/maintenance`);
  historyFor = id;
  field(historyLookup, "id").value = id;
  historyForm.hidden = !allowAppend;
  const items = history.map(item => {
    const line = document.createElement("li");
    line.append(node("strong", `${item.maintenance_date} · ${item.type}`),
      node("p", item.description), node("p", item.result));
    return line;
  });
  element("history").replaceChildren(...(items.length ? items : [node("li", "No maintenance records.")]));
}

function onSubmit(form, handler) {
  form.addEventListener("submit", event => {
    event.preventDefault();
    handle(async () => {
      const button = event.submitter || form.querySelector("button[type=submit]");
      if (button?.disabled) return;
      if (button) button.disabled = true;
      try {
        await handler(Object.fromEntries(new FormData(form)));
      } finally {
        if (button) button.disabled = false;
      }
    });
  });
}

onSubmit(searchForm, list);
onSubmit(equipmentForm, async values => {
  values.name = values.name.trim();
  if (!values.name) throw new Error("Enter an equipment name.");
  const updating = editing !== null;
  await request(updating ? `${inventory}/${editing}` : inventory, updating ? "PATCH" : "POST", values);
  resetEdit();
  await refresh();
  feedback(updating ? "Equipment updated." : "Equipment registered.");
});
onSubmit(historyLookup, async ({id}) => {
  let active = true;
  try {
    await request(`${inventory}/${id}`);
  } catch {
    active = false;
  }
  await showHistory(id, active);
});
onSubmit(historyForm, async values => {
  for (const name of ["description", "type", "result"]) {
    values[name] = values[name].trim();
    if (!values[name]) throw new Error("Enter a description, type and result.");
  }
  if (values.maintenance_date > new Date().toISOString().slice(0, 10)) {
    throw new Error("Maintenance date cannot be in the future.");
  }
  const id = historyFor;
  if (!id || historyForm.hidden) return;
  await request(`${inventory}/${id}/maintenance`, "POST", values);
  historyForm.reset();
  await showHistory(id, true);
  feedback("Maintenance record added.");
});

element("cancel").addEventListener("click", resetEdit);
handle(refresh);
