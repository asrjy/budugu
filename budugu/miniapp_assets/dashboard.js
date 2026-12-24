"use strict";

const telegram = window.Telegram?.WebApp;
const localPreview = location.hostname === "127.0.0.1" && location.hash.startsWith("#demo=");
const launch = telegram?.initData || (localPreview ? new URLSearchParams(location.hash.slice(1)).get("demo") : "");
const content = document.querySelector("#content");
const notice = document.querySelector("#notice");
const editor = document.querySelector("#editor");
const form = document.querySelector("#meal-form");
const mealDate = document.querySelector("#meal-date");
const portion = document.querySelector("#portion");
const theme = matchMedia("(prefers-color-scheme: dark)");
const state = { view: "today", date: "", period: 7, metric: "kcal" };
let loading;
let editing;
let writing = false;

function applyTheme() {
  document.documentElement.dataset.theme = telegram?.initData
    ? telegram.colorScheme
    : theme.matches ? "dark" : "light";
}
applyTheme();
theme.addEventListener("change", applyTheme);
telegram?.onEvent("themeChanged", applyTheme);
telegram?.ready();
telegram?.expand();

function node(tag, attrs = {}, ...children) {
  const item = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) item.setAttribute(key, value);
  for (const child of children) if (child != null) item.append(child);
  return item;
}

function button(label, action, style = "secondary") {
  const item = node("button", { type: "button", class: style }, label);
  item.addEventListener("click", () => action(item));
  return item;
}

function heading(title, sub, controls) {
  return node("div", { class: "heading" }, node("div", {}, node("h1", {}, title),
    sub && node("p", {}, sub)), controls);
}

function card(title, ...children) {
  return node("section", { class: "card" }, node("div", { class: "section-top" }, node("h2", {}, title)), ...children);
}

const empty = text => node("p", { class: "empty" }, text);
const muted = text => node("p", { class: "muted" }, text);
const format = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
const numeric = value => typeof value === "number" ? format.format(value) : String(value ?? "—");
const withUnit = (value, unit) => value == null ? "—" : numeric(value) + (unit ? " " + unit : "");
const dateOnly = value => new Date(value + "T12:00:00Z");
const dateFormat = new Intl.DateTimeFormat(undefined, { weekday: "long", day: "numeric", month: "long", timeZone: "UTC" });
const shortDate = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", timeZone: "UTC" });
const capitalize = value => value.charAt(0).toUpperCase() + value.slice(1);

function shiftDay(day, offset) {
  const date = dateOnly(day);
  date.setUTCDate(date.getUTCDate() + offset);
  return date.toISOString().slice(0, 10);
}

function displayDue(due) {
  if (!due) return "No deadline";
  const [day, time] = due.split("T");
  return shortDate.format(dateOnly(day)) + (time ? " · " + time.slice(0, 5) : "");
}

function showNotice(text, success = false) {
  notice.textContent = text;
  notice.hidden = !text;
  notice.classList.toggle("success", success);
}

async function api(body, signal) {
  if (!launch) throw new Error("Open the dashboard from your Budugu chat in Telegram.");
  const response = await fetch("api", {
    method: "POST",
    credentials: "omit",
    headers: { "Content-Type": "application/json", Authorization: "tma " + launch },
    body: JSON.stringify(body), signal,
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload?.data) throw new Error(payload?.error || "Budugu could not be reached. Try Refresh.");
  return payload.data;
}

async function save(body, control, errorBox) {
  if (writing) return false;
  writing = true;
  control.disabled = true;
  if (errorBox) errorBox.hidden = true;
  try {
    const result = await api({ view: "write", operation_id: crypto.randomUUID(), ...body });
    if (editor.open) editor.close();
    showNotice(result.message, true);
    await load();
    return true;
  } catch (error) {
    if (errorBox) {
      errorBox.textContent = error.message;
      errorBox.hidden = false;
    } else {
      showNotice(error.message);
    }
    return false;
  } finally {
    writing = false;
    control.disabled = false;
  }
}

function row(title, detail, actions) {
  return node("div", { class: "item" }, node("div", {}, node("h3", {}, title),
    detail && node("small", {}, detail)), actions);
}

function nutritionPanel(data) {
  const { totals, meals, nutrition, drafts, day } = data;
  const energy = meals.length || nutrition.complete ? totals.kcal : null;
  const labels = { protein: "Protein", carbs: "Carbs", fat: "Fat", fiber: "Fiber" };
  const macro = Object.entries(labels).map(([key, label]) => node("div", {},
    node("span", { class: "muted" }, label),
    node("strong", { class: "nutrient" }, withUnit(energy == null ? null : totals[key], "g"))));
  const slots = Object.entries(nutrition.slots).map(([slot, status]) => {
    const pending = drafts.some(meal => meal.slot === slot);
    const info = status === "logged" ? "Logged" : pending ? "Pending" : status === "skipped" ? "Skipped" : "Missing";
    return node("div", { class: "slot" }, node("span", {}, slot),
      node("span", { class: "muted" }, info),
      status !== "logged" && !pending ? button(status === "skipped" ? "Reopen" : "Skip", control =>
        save({ action: "meal_skip", day, slot, skipped: status !== "skipped" }, control)) : null);
  });
  return node("section", { class: "hero", "aria-label": "Nutrition" },
    node("div", {}, node("p", { class: "muted" }, "Logged nutrition · " + capitalize(nutrition.status)),
      node("p", { class: "energy" }, node("strong", {}, numeric(energy)), node("span", { class: "muted" }, "kcal")),
      node("div", { class: "macro-grid" }, ...macro)),
    node("div", {}, node("h2", {}, "Meal slots"), ...slots));
}

function editMeal(meal, day) {
  editing = meal;
  document.querySelector("#meal-title").textContent = meal.name;
  document.querySelector("#editor-error").hidden = true;
  mealDate.value = day;
  portion.value = 100;
  updatePreview();
  editor.showModal();
}

function updatePreview() {
  if (!editing) return;
  const factor = portion.valueAsNumber / 100;
  document.querySelector("#meal-preview").textContent = Number.isFinite(factor)
    ? `${withUnit(editing.kcal * factor, "kcal")} · ${withUnit(editing.protein * factor, "g protein")}`
    : "Enter the adjusted portion.";
}
portion.addEventListener("input", updatePreview);
document.querySelector("#close-editor").addEventListener("click", () => editor.close());
form.addEventListener("submit", event => {
  event.preventDefault();
  if (!editing) return;
  save({ action: "edit_meal", id: editing.id, revision: editing.revision,
    day: mealDate.value, factor: portion.valueAsNumber / 100 },
    form.querySelector("[type=submit]"), document.querySelector("#editor-error"));
});

const recoveryLabels = {
  sleep_minutes: ["Sleep", "min"], sleep_score: ["Sleep score", ""], hrv: ["Overnight HRV", "ms"],
  body_battery_max: ["Body Battery peak", ""],
};

function renderDay(data) {
  const { meals, drafts, day, today, activities, recovery } = data;
  const controls = node("div", { class: "controls" });
  if (state.view === "history") {
    const picker = node("input", { type: "date", "aria-label": "History date", value: day });
    picker.addEventListener("change", () => { if (picker.value) navigateDate(picker.value); });
    controls.append(button("‹", () => navigateDate(shiftDay(day, -1))), picker,
      button("›", () => navigateDate(shiftDay(day, 1))));
    controls.firstChild.setAttribute("aria-label", "Previous day");
    controls.lastChild.setAttribute("aria-label", "Next day");
  } else {
    controls.append(button("View history", () => { state.date = today; selectView("history"); }));
  }
  const mealRows = meals.map(meal => row(meal.name, [
    meal.slot && capitalize(meal.slot), withUnit(meal.kcal, "kcal"), withUnit(meal.protein, "g protein"),
  ].filter(Boolean).join(" · "), button("Edit", () => editMeal(meal, day), "secondary")));
  const draftRows = drafts.map(meal => row(meal.name, "Awaiting confirmation · " + withUnit(meal.kcal, "kcal"),
    node("div", { class: "actions" },
      button("Log", control => save({ action: "approve_draft", id: meal.id, revision: meal.revision }, control), "primary"),
      button("Discard", control => save({ action: "discard_draft", id: meal.id, revision: meal.revision }, control), "text-button"))));
  const activityRows = activities.map(activity => row(activity.label, numeric(activity.value)));
  const recoveryRows = recovery.filter(reading => recoveryLabels[reading.metric]).map(reading => {
    const [label, unit] = recoveryLabels[reading.metric];
    return row(label, withUnit(reading.value, unit));
  });
  const list = card("Meals", ...(mealRows.length ? mealRows : [empty("No meals logged for this date.")]));
  const left = node("div", { class: "stack" }, draftRows.length ? card("Meal drafts", ...draftRows) : null, list);
  const right = node("div", { class: "stack" },
    card("Activity & notes", ...(activityRows.length ? activityRows : [empty("No activity or notes recorded.")])),
    card("Recovery", ...(recoveryRows.length ? recoveryRows : [empty("No Garmin recovery readings for this date.")])));
  content.replaceChildren(
    heading(state.view === "today" ? "Today" : "History", dateFormat.format(dateOnly(day)), controls),
    nutritionPanel(data), node("div", { class: "layout" }, left, right));
}

const metrics = {
  kcal: ["Energy intake", "kcal"], protein: ["Protein", "g"], steps: ["Steps", "steps"],
  sleep_minutes: ["Sleep duration", "min"], resting_hr: ["Resting heart rate", "bpm"],
  hrv: ["Overnight HRV", "ms"], body_battery_max: ["Body Battery peak", "points"],
};

function renderTrends(data) {
  const range = node("select", { "aria-label": "Trend period" },
    node("option", { value: "7" }, "7 days"), node("option", { value: "30" }, "30 days"));
  range.value = state.period;
  range.addEventListener("change", () => { state.period = Number(range.value); load(); });
  const metric = node("select", { "aria-label": "Trend metric" }, ...Object.entries(metrics)
    .map(([key, [label]]) => node("option", { value: key }, label)));
  metric.value = state.metric;
  metric.addEventListener("change", () => {
    state.metric = metric.value;
    renderTrends(data);
    content.querySelector("select[aria-label='Trend metric']").focus();
  });
  const [label, unit] = metrics[state.metric];
  const observed = data.days.filter(day => day[state.metric] != null);
  const max = Math.max(1, ...observed.map(day => day[state.metric]));
  const bars = data.days.map(day => {
    const value = day[state.metric];
    return node("div", { class: value == null ? "bar missing" : "bar",
      style: `--height:${value == null ? 0 : 100 * value / max}%`,
      title: shortDate.format(dateOnly(day.day)) + " · " + (value == null ? "No reading" : withUnit(value, unit)) });
  });
  const table = node("table", {},
    node("thead", {}, node("tr", {}, node("th", { scope: "col" }, "Date"), node("th", { scope: "col" }, label))),
    node("tbody", {}, ...data.days.map(day => node("tr", {}, node("th", { scope: "row" }, shortDate.format(dateOnly(day.day))),
      node("td", {}, day[state.metric] == null ? "No reading" : withUnit(day[state.metric], unit))))));
  const details = node("details", {}, node("summary", {}, "Daily values"), table);
  const chart = observed.length ? node("div", {},
    node("div", { class: "chart", "aria-hidden": "true" }, ...bars),
    node("div", { class: "chart-labels muted", "aria-hidden": "true" },
      shortDate.format(dateOnly(data.days[0].day)), shortDate.format(dateOnly(data.days.at(-1).day))), details)
    : empty("No readings in this period.");
  const coverage = `${observed.length} of ${data.days.length} days`;
  content.replaceChildren(heading("Trends", coverage, node("div", { class: "controls" }, metric, range)),
    card(label, muted(["kcal", "protein"].includes(state.metric)
      ? "Only complete meal days are plotted. Pale marks show missing days."
      : "Pale marks show days without a reading."), chart));
}

function renderAgenda(data) {
  const commitments = data.commitments.map(item => row(item.title, displayDue(item.deadline),
    button("Done", control => save({ action: "complete_commitment", id: item.id, revision: item.revision }, control))));
  const reminders = data.reminders.map(item =>
    row(item.title, displayDue(item.due) + (item.repeat === "once" ? "" : " · " + item.repeat.split(":")[0])));
  const goals = data.goals.map(item => row(item.title, [
    item.value == null ? "No data" : numeric(item.value),
    item.target == null ? null : "Target " + withUnit(item.target, item.unit),
    item.available == null ? null : `${item.available}/${item.expected} measured days`,
  ].filter(part => part != null).join(" · ")));
  const schedule = node("form", { class: "schedule" });
  for (const slot of ["breakfast", "lunch", "dinner"]) {
    schedule.append(node("label", {}, slot, node("input", { name: slot, type: "time", value: data.meal_checkins[slot] || "" })));
  }
  const submit = node("button", { class: "primary", type: "submit" }, "Save check-in times");
  schedule.append(muted("Use your tracker’s local time. Clear a time to turn off that prompt."), submit);
  schedule.addEventListener("submit", event => {
    event.preventDefault();
    save({ action: "meal_checkins", schedule: Object.fromEntries([...new FormData(schedule)].filter(pair => pair[1])),
      revision: data.checkins_revision }, submit);
  });
  content.replaceChildren(heading("Agenda", "Commitments, reminders and goals"),
    node("div", { class: "layout" },
      node("div", { class: "stack" }, card("Commitments", ...(commitments.length ? commitments : [empty("All caught up.")])),
        card("Reminders", ...(reminders.length ? reminders : [empty("No reminders scheduled.")]))),
      node("div", { class: "stack" }, card("Goals", ...(goals.length ? goals : [empty("No active goals.")])),
        card("Meal check-ins", schedule))));
}

function navigateDate(day) {
  state.date = day;
  showNotice("");
  load();
}

function selectView(view) {
  state.view = view;
  for (const tab of document.querySelectorAll("nav button")) {
    if (tab.dataset.view === view) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  showNotice("");
  load();
}

async function load() {
  loading?.abort();
  const controller = new AbortController();
  loading = controller;
  content.setAttribute("aria-busy", "true");
  try {
    const view = state.view;
    const body = view === "trends" ? { view, days: state.period }
      : view === "agenda" ? { view } : { view: "day", day: view === "history" ? state.date : "" };
    const data = await api(body, controller.signal);
    if (controller.signal.aborted) return;
    if (view === "agenda") renderAgenda(data);
    else if (view === "trends") renderTrends(data);
    else {
      if (view === "history") state.date = data.day;
      renderDay(data);
    }
  } catch (error) {
    if (controller.signal.aborted) return;
    content.replaceChildren(heading("Budugu", ""), empty(error.message));
  } finally {
    if (loading === controller) content.setAttribute("aria-busy", "false");
  }
}

for (const tab of document.querySelectorAll("nav button")) tab.addEventListener("click", () => selectView(tab.dataset.view));
document.querySelector("#refresh").addEventListener("click", () => { showNotice(""); load(); });
if (localPreview) document.querySelector(".brand").append(node("small", { class: "muted" }, "Sample data"));
load();
