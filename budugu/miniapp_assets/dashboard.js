"use strict";

const telegram = window.Telegram?.WebApp;
const localPreview = location.hostname === "127.0.0.1" && location.hash.startsWith("#demo=");
const launch = telegram?.initData || (localPreview ? new URLSearchParams(location.hash.slice(1)).get("demo") : "");
const content = document.querySelector("#content");
const notice = document.querySelector("#notice");
const refreshButton = document.querySelector("#refresh");
const editor = document.querySelector("#editor");
const form = document.querySelector("#meal-form");
const mealFields = {
  name: document.querySelector("#meal-name"),
  summary: document.querySelector("#meal-summary"),
  note: document.querySelector("#meal-note"),
};
const mealDate = document.querySelector("#meal-date");
const portion = document.querySelector("#portion");
const deleteDialog = document.querySelector("#delete-dialog");
const deleteForm = document.querySelector("#delete-meal-form");
const memoryDialog = document.querySelector("#memory-dialog");
const memoryValue = document.querySelector("#memory-value");
const memorySubmit = document.querySelector("#save-memory");
const memoryError = document.querySelector("#memory-error");
const theme = matchMedia("(prefers-color-scheme: dark)");
const state = { view: "today", date: "", weekly: false, week: "", period: 7, metric: "balance",
  insights: false, memoryQuery: "" };
let loading;
let editing;
let deleting;
let memoryEdit;
let writing = false;

const themeButton = document.querySelector("#theme-toggle");
let themeChoice;
try { themeChoice = localStorage.getItem("budugu-theme"); } catch { /* Storage may be disabled in a WebView. */ }
function applyTheme() {
  const scheme = themeChoice || (telegram?.initData ? telegram.colorScheme : theme.matches ? "dark" : "light");
  document.documentElement.dataset.theme = scheme;
  themeButton.setAttribute("aria-label", scheme === "dark" ? "Switch to light theme" : "Switch to dark theme");
}
themeButton.addEventListener("click", () => {
  themeChoice = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme();
  try { localStorage.setItem("budugu-theme", themeChoice); } catch { /* Keep the session choice. */ }
});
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

function externalLink(label, href, style = "secondary") {
  return node("a", { href, target: "_blank", rel: "noopener noreferrer", class: style }, label);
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
const weekday = new Intl.DateTimeFormat(undefined, { weekday: "short", timeZone: "UTC" });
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
    errorBox?.closest("dialog")?.close();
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

function row(title, detail, actions, detailClass = "") {
  return node("div", { class: "item" }, node("div", {}, node("h3", {}, title),
    detail && node("small", { class: detailClass }, detail)), actions);
}

function duration(minutes) {
  if (minutes == null) return "—";
  const rounded = Math.round(minutes);
  const hours = Math.floor(rounded / 60);
  return hours ? `${hours}h ${rounded % 60}m` : `${rounded}m`;
}

function signed(value) {
  return value == null ? "—" : (value < 0 ? "−" : value > 0 ? "+" : "") + numeric(Math.abs(value));
}

function metricValue(value, unit = "", formatter = numeric) {
  return node("div", { class: "metric-value" }, node("strong", {}, formatter(value)),
    value != null && unit ? node("span", { class: "unit" }, unit) : null);
}

function energyPanel(data) {
  const { totals, meals, nutrition, day, today, metrics } = data;
  const hasIntake = meals.length > 0 || nutrition.complete;
  const { balance, burn, active_burn: activeBurn, steps, step_goal: stepGoal } = metrics;
  const hasGoal = steps != null && stepGoal > 0;
  const direction = balance == null || balance === 0 || (day !== today && !nutrition.complete) ? "neutral"
    : balance < 0 ? "deficit" : "surplus";
  const label = { neutral: "Energy balance", deficit: "Calorie deficit", surplus: "Calorie surplus" }[direction];
  const context = day === today ? "So far today" : !nutrition.complete ? "Partial meal log" : null;
  const detail = balance != null ? "Logged intake minus Garmin total burn."
    : burn == null && hasIntake ? "Waiting for Garmin burn." : "Log meals and sync Garmin to see your balance.";

  const macros = [["Protein", "protein"], ["Carbs", "carbs"], ["Fat", "fat"], ["Fiber", "fiber"]]
    .map(([name, key]) => node("div", {}, node("dt", {}, name),
      node("dd", {}, withUnit(hasIntake ? totals[key] : null, "g"))));
  const readout = (name, value, unit, extra, progress) => node("div", { class: "energy-readout" },
    node("h3", {}, name), metricValue(value, unit), extra ? node("p", {}, extra) : null, progress);

  return node("section", { class: "hero", "aria-label": "Energy overview" },
    node("div", { class: "hero-top" },
      node("div", { class: "balance-number " + direction }, metricValue(balance, "kcal", signed)),
      node("h2", {}, label, context ? " · " + context : null),
      node("p", { class: "hero-note" }, detail)),
    node("div", { class: "hero-readouts" },
      readout("Intake", hasIntake ? totals.kcal : null, "kcal", nutrition.complete ? null : "Logged meals"),
      readout("Burn", burn, "kcal", activeBurn == null ? "Garmin total" : `${numeric(activeBurn)} active`),
      readout("Steps", steps, "", hasGoal ? `of ${numeric(stepGoal)}` : "Garmin steps",
        hasGoal ? node("progress", { value: Math.min(steps, stepGoal), max: stepGoal,
          "aria-label": "Progress toward step goal" }) : null)),
    node("dl", { class: "macro-grid" }, ...macros));
}

function wakeTiming(offset) {
  return offset == null ? "Near wake-up" : offset === 0 ? "At wake-up"
    : `${Math.abs(offset)}m ${offset < 0 ? "before" : "after"} wake`;
}

function wellnessCards(data) {
  const readings = Object.fromEntries(data.recovery.map(item => [item.metric, item.value]));
  const tiles = [
    ["Sleep", readings.sleep_minutes, "", readings.sleep_score != null ? `Score ${numeric(readings.sleep_score)}` : "Garmin sleep", duration],
    ["Body Battery", readings.body_battery_latest, "/ 100", data.day === data.today ? "Latest from Garmin" : "Last reading of the day"],
    ["Overnight HRV", readings.hrv, "ms", "Nightly avg"],
  ];
  return node("section", { class: "wellness-grid", "aria-label": "Activity and recovery overview" },
    ...tiles.map(([label, value, unit, subtitle, formatter]) =>
      node("div", { class: "wellness-tile" }, node("h2", {}, label),
        metricValue(value, unit, formatter), node("p", {}, subtitle))));
}

function mealSlots(data) {
  const { nutrition, drafts, day } = data;
  const slots = Object.entries(nutrition.slots).map(([slot, status]) => {
    const pending = drafts.some(meal => meal.slot === slot);
    const label = status === "logged" ? "Logged" : pending ? "Pending" : status === "skipped" ? "Skipped" : "Missing";
    const action = status === "skipped" ? "Reopen" : "Skip";
    const control = status !== "logged" && !pending ? button(action, element =>
      save({ action: "meal_skip", day, slot, skipped: status !== "skipped" }, element), "text-button") : null;
    if (control) control.setAttribute("aria-label", action + " " + slot);
    return node("div", { class: "slot" }, node("strong", {}, capitalize(slot)),
      node("span", { class: "slot-status", "data-status": label.toLowerCase() }, label), control);
  });
  return card("Meal slots", ...slots);
}

function editMeal(meal, day) {
  const initial = {};
  for (const [key, input] of Object.entries(mealFields)) {
    input.value = meal[key] ?? "";
    initial[key] = input.value;
  }
  editing = { ...meal, initial };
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
  const changes = {};
  for (const [key, input] of Object.entries(mealFields)) {
    if (input.value !== editing.initial[key]) changes[key] = input.value.trim();
  }
  save({ action: "edit_meal", id: editing.id, revision: editing.revision,
    day: mealDate.value, factor: portion.valueAsNumber / 100, ...changes },
    form.querySelector("[type=submit]"), document.querySelector("#editor-error"));
});

function confirmMealDeletion(meal) {
  deleting = meal;
  document.querySelector("#delete-meal-name").textContent = meal.name;
  document.querySelector("#delete-meal-error").hidden = true;
  deleteDialog.showModal();
}

document.querySelector("#cancel-delete").addEventListener("click", () => deleteDialog.close());
deleteForm.addEventListener("submit", event => {
  event.preventDefault();
  if (!deleting) return;
  save({ action: "delete_meal", id: deleting.id, revision: deleting.revision },
    deleteForm.querySelector("[type=submit]"), document.querySelector("#delete-meal-error"));
});

const recoveryLabels = {
  deep_sleep_minutes: ["Deep sleep", "", duration], rem_sleep_minutes: ["REM sleep", "", duration],
  body_battery_wake: ["Body Battery at wake-up", "points"],
  body_battery_min: ["Body Battery low", "points"],
};

function historyControls(day, latest) {
  const mode = node("div", { class: "range-control", role: "group", "aria-label": "History period" });
  for (const weekly of [false, true]) {
    const option = button(weekly ? "Weekly" : "Daily", () => {
      if (weekly === state.weekly) return;
      state.weekly = weekly;
      state.week = state.date;
      showNotice("");
      load();
    }, "range-button");
    option.setAttribute("aria-pressed", String(weekly === state.weekly));
    mode.append(option);
  }
  const step = state.weekly ? 7 : 1;
  const period = state.weekly ? "week" : "day";
  const picker = node("input", { type: "date", "aria-label": "History date", value: day, max: latest });
  picker.addEventListener("change", () => {
    if (picker.value && picker.validity.valid) navigateDate(picker.value);
    else picker.value = day;
  });
  const prev = button("‹", () => navigateDate(shiftDay(day, -step)));
  const next = button("›", () => navigateDate(shiftDay(day, step)));
  prev.setAttribute("aria-label", "Previous " + period);
  next.setAttribute("aria-label", "Next " + period);
  next.disabled = day === latest;
  return node("div", { class: "controls history-controls" }, mode,
    node("div", { class: "controls" }, prev, picker, next));
}

function coachCard(notes) {
  if (!notes?.length) return null;
  const blocks = [];
  let list = null;
  for (const { type, text } of notes) {
    const listTag = type === "numbered_list_item" ? "ol" : type === "bulleted_list_item" ? "ul" : null;
    if (listTag) {
      if (list?.localName !== listTag) {
        list = node(listTag);
        blocks.push(list);
      }
      list.append(node("li", {}, text));
    } else {
      list = null;
      blocks.push(node(type === "heading_3" ? "h3" : "p", {}, text));
    }
  }
  return card("Coach · workouts", node("div", { class: "coach-note" }, ...blocks));
}

function renderWeekly(data) {
  const range = shortDate.format(dateOnly(data.start)) + " – " + shortDate.format(dateOnly(data.end));
  const table = node("table", { class: "weekly-summary" },
    node("tbody", {}, ...data.rows.map(([name, value]) => node("tr", {},
      node("th", { scope: "row" }, name), node("td", {}, value)))));
  content.replaceChildren(heading("History", range, historyControls(data.end, data.latest)),
    node("div", { class: "stack" },
      card("Weekly summary", data.published ? null : muted("Calculated from local tracker entries."), table),
      coachCard(data.coach_notes)));
}

function mealRow(meal, nutrition, ...actions) {
  const characters = Array.from(meal.name);
  const maxTitleLength = 48;
  const shortened = characters.length > maxTitleLength;
  const prefix = shortened ? characters.slice(0, maxTitleLength - 1).join("") : "";
  const title = shortened ? (prefix.replace(/\s+\S*$/, "") || prefix) + "…" : meal.name;
  const fullDetails = [shortened && meal.name, meal.note, meal.assumption].filter(Boolean);
  return node("div", { class: "item meal-item" },
    node("div", {}, node("h3", {}, title), node("small", {}, nutrition)),
    node("div", { class: "meal-actions" }, ...actions),
    meal.summary ? node("p", { class: "meal-summary" }, meal.summary) : null,
    fullDetails.length ? node("details", { class: "meal-details" }, node("summary", {}, "Details"),
      ...fullDetails.map(detail => node("p", {}, detail))) : null);
}

function renderDay(data) {
  const { meals, drafts, day, latest, activities, recovery } = data;
  const controls = state.view === "history" ? historyControls(day, latest)
    : button("View history", () => selectView("history"));
  const mealRows = meals.map(meal => mealRow(meal, [
    meal.slot && capitalize(meal.slot), withUnit(meal.kcal, "kcal"), withUnit(meal.protein, "g protein"),
  ].filter(Boolean).join(" · "),
    button("Edit", () => editMeal(meal, day)),
    button("Delete", () => confirmMealDeletion(meal), "text-button danger")));
  const draftRows = drafts.map(meal => mealRow(meal, "Confirm in chat · " + withUnit(meal.kcal, "kcal"),
    button("Discard", control => save({ action: "discard_draft", id: meal.id, revision: meal.revision }, control), "text-button")));
  const activityRows = activities.map(activity => row(activity.label, numeric(activity.value), null, "note-text"));
  const recoveryRows = recovery.filter(reading => recoveryLabels[reading.metric]).map(reading => {
    const [label, unit, formatter] = recoveryLabels[reading.metric];
    const value = formatter ? formatter(reading.value) : withUnit(reading.value, unit);
    return row(label, reading.metric === "body_battery_wake" ? `${value} · ${wakeTiming(data.wake_offset_minutes)}` : value);
  });
  const list = card("Meals", ...(mealRows.length ? mealRows : [empty("No meals logged for this date.")]));
  const left = node("div", { class: "stack" }, draftRows.length ? card("Meal drafts", ...draftRows) : null, list);
  if (data.metrics.resting_hr != null) recoveryRows.unshift(row("Resting heart rate", withUnit(data.metrics.resting_hr, "bpm")));
  if (data.metrics.stress != null) recoveryRows.unshift(row("Average stress", withUnit(data.metrics.stress, "points")));
  const right = node("div", { class: "stack" }, mealSlots(data),
    recoveryRows.length ? card("Recovery details", ...recoveryRows) : null,
    activityRows.length ? card("Activity & notes", ...activityRows) : null);
  content.replaceChildren(
    heading(state.view === "today" ? "Today" : "History", dateFormat.format(dateOnly(day)), controls),
    energyPanel(data), wellnessCards(data), node("div", { class: "layout" }, left, right));
}

const metricGroups = [
  ["Energy & nutrition", {
    balance: ["Energy balance", "kcal"], kcal: ["Calories consumed", "kcal"], burn: ["Calories burned", "kcal"],
    protein: ["Protein", "g"], carbs: ["Carbs", "g"], fat: ["Fat", "g"], fiber: ["Fiber", "g"],
  }],
  ["Activity", {
    steps: ["Steps", ""], active_burn: ["Active calories", "kcal"], stress: ["Average stress", "points"],
  }],
  ["Recovery", {
    sleep_minutes: ["Sleep duration", "", duration], sleep_score: ["Sleep score", "points"],
    body_battery_wake: ["Body Battery at wake-up", "points"], body_battery_max: ["Body Battery daily high", "points"],
    body_battery_min: ["Body Battery low", "points"], hrv: ["Overnight HRV", "ms"],
    resting_hr: ["Resting heart rate", "bpm"], deep_sleep_minutes: ["Deep sleep", "", duration],
    rem_sleep_minutes: ["REM sleep", "", duration],
  }],
];
const metrics = Object.assign({}, ...metricGroups.map(([, group]) => group));
const trendHighlights = ["balance", "steps", "sleep_minutes", "body_battery_wake"];
const trendNotes = {
  balance: "Logged intake minus Garmin total burn. Partial logs and today’s balance are excluded from the average and net total.",
  body_battery_max: "Highest Body Battery recorded during the day. This may differ from the wake-up reading.",
  body_battery_wake: "Closest Garmin Body Battery reading within 30 minutes of the recorded end of sleep.",
  burn: "Garmin total burn includes active and resting calories. Today’s reading is still accumulating.",
  steps: "Garmin step count. Today’s reading is still accumulating.",
  active_burn: "Garmin active calories. Today’s reading is still accumulating.",
};
const nutritionMetrics = new Set(["kcal", "protein", "carbs", "fat", "fiber"]);

function formatMetric(key, value, includeUnit = true) {
  const [, unit, formatter] = metrics[key];
  if (value == null) return "—";
  if (formatter) return formatter(value);
  const text = key === "balance" ? signed(value) : numeric(value);
  return includeUnit && unit ? text + " " + unit : text;
}

function balanceContext(day, key) {
  if (key !== "balance") return "";
  if (day.balance_status === "partial") return " · partial log";
  if (day.balance_status === "today") return " · so far";
  return "";
}

function trendPlot(days, key, compact = false) {
  const signedAxis = key === "balance";
  const magnitudes = days.map(day => Math.abs(day[key] ?? 0));
  const max = Math.max(1, ...magnitudes);
  const scale = 10 ** Math.floor(Math.log10(max));
  const top = Math.ceil(max / (scale / 2)) * (scale / 2);
  const classes = ["plot-bars", signedAxis ? "signed" : "", compact ? "compact" : ""].join(" ");
  const bars = node("div", { class: classes, "aria-hidden": "true" });
  for (const day of days) {
    const value = day[key];
    const context = balanceContext(day, key);
    const side = value == null ? "missing" : value === 0 ? "zero" : signedAxis && value < 0 ? "negative"
      : signedAxis ? "positive" : "regular";
    const size = value == null ? 0 : Math.abs(value) / top * (signedAxis ? 50 : 100);
    bars.append(node("div", { class: "plot-column", title: shortDate.format(dateOnly(day.day)) + " · " +
      (value == null ? "No reading" : formatMetric(key, value) + context) },
    node("span", { class: "plot-mark " + side + (context ? " provisional" : ""), style: `--bar-size:${size}%` })));
  }
  if (compact) return bars;
  const labels = signedAxis ? [top, 0, -top] : [top, top / 2, 0];
  const axis = node("div", { class: "plot-axis", "aria-hidden": "true" },
    ...labels.map(value => node("span", {}, formatMetric(key, value, false))));
  const dates = days.length === 7
    ? node("div", { class: "chart-labels weekly muted", "aria-hidden": "true" },
      ...days.map(day => node("span", {}, weekday.format(dateOnly(day.day)))))
    : node("div", { class: "chart-labels muted", "aria-hidden": "true" },
      node("span", {}, shortDate.format(dateOnly(days[0].day))),
      node("span", {}, shortDate.format(dateOnly(days.at(-1).day))));
  return node("div", { class: "plot" }, axis, bars, dates);
}

function trendStats(days, key) {
  const available = days.filter(day => day[key] != null);
  const finalized = key === "balance" ? available.filter(day => !balanceContext(day, key)) : available;
  const values = finalized.map(day => day[key]);
  const net = values.reduce((sum, value) => sum + value, 0);
  return { count: values.length, available: available.length, net,
    average: values.length ? Math.round(net / values.length) : null };
}

function renderTrends(data) {
  const { days } = data;
  const range = node("div", { class: "range-control", role: "group", "aria-label": "Trend period" });
  for (const length of [7, 30]) {
    const control = button(`${length} days`, () => {
      if (length === state.period) return;
      state.period = length;
      load();
    }, "range-button");
    control.setAttribute("aria-pressed", String(length === state.period));
    range.append(control);
  }
  const choose = node("select", { "aria-label": "Trend metric" },
    ...metricGroups.map(([label, group]) => node("optgroup", { label },
      ...Object.entries(group).map(([key, [name]]) => node("option", { value: key }, name)))));
  choose.value = state.metric;
  choose.addEventListener("change", () => {
    state.metric = choose.value;
    renderTrends(data);
    content.querySelector("select[aria-label='Trend metric']").focus();
  });

  const highlights = trendHighlights.map(key => {
    const [label] = metrics[key];
    const stats = trendStats(days, key);
    const tile = node("button", { type: "button", class: "trend-tile", "data-metric": key,
      "aria-pressed": String(state.metric === key) },
      node("span", { class: "trend-name" }, label),
      node("strong", { class: "trend-value" }, formatMetric(key, stats.average)),
      node("span", { class: "trend-coverage" }, stats.count ? `Avg · ${stats.count}/${days.length} days`
        : stats.available ? "No finalized days" : "No readings"),
      stats.available ? trendPlot(days, key, true) : null);
    tile.addEventListener("click", () => {
      state.metric = key;
      renderTrends(data);
      const detail = document.querySelector("#trend-detail");
      detail.focus({ preventScroll: true });
      detail.scrollIntoView({ block: "start" });
    });
    return tile;
  });

  const key = state.metric;
  const [label] = metrics[key];
  const stats = trendStats(days, key);
  const averageDays = key === "balance" ? "finalized days" : "days";
  const summary = stats.count ? `Daily average ${formatMetric(key, stats.average)} · ${stats.count} of ${days.length} ${averageDays}`
    : stats.available ? "No finalized days in this period." : "No readings in this period.";
  const table = node("table", {},
    node("thead", {}, node("tr", {}, node("th", { scope: "col" }, "Date"), node("th", { scope: "col" }, label))),
    node("tbody", {}, ...days.map(day => node("tr", {},
      node("th", { scope: "row" }, shortDate.format(dateOnly(day.day)), balanceContext(day, key)),
      node("td", {}, day[key] == null ? "No reading" : formatMetric(key, day[key]))))));
  const detail = node("section", { class: "card trend-detail", id: "trend-detail", tabindex: "-1" },
    node("div", { class: "section-top" }, node("h2", {}, label), choose),
    node("p", { class: "chart-summary" }, summary),
    trendNotes[key] ? muted(trendNotes[key])
      : nutritionMetrics.has(key) ? muted("Only days with a complete meal log are included.") : null,
    stats.available ? trendPlot(days, key) : null,
    key === "balance" && stats.available ? node("div", { class: "chart-footer" },
      node("p", { class: "balance-legend" }, node("span", { class: "key deficit" }, "Deficit"),
        node("span", { class: "key surplus" }, "Surplus"),
        stats.count < stats.available ? node("span", { class: "key provisional" }, "Provisional") : null,
        stats.available < days.length ? node("span", { class: "key missing" }, "No value") : null),
      stats.count ? node("p", { class: "muted" }, `Net on finalized days ${formatMetric(key, Math.round(stats.net))}`) : null) : null,
    stats.available ? node("details", {}, node("summary", {}, "Daily values"), table) : null);
  content.replaceChildren(
    heading("Trends", `${shortDate.format(dateOnly(days[0].day))} – ${shortDate.format(dateOnly(days.at(-1).day))}`,
      node("div", { class: "controls" }, range, button("Insights", () => showInsights(true)))),
    node("div", { class: "trend-grid", "aria-label": "Trend highlights" }, ...highlights),
    detail);
}

function showInsights(open) {
  state.insights = open;
  showNotice("");
  load();
}

function renderInsights(data) {
  const range = shortDate.format(dateOnly(data.start)) + " – " + shortDate.format(dateOnly(data.end));
  const findings = data.findings.map(finding => {
    const groups = finding.groups.map(group => node("div", {},
      node("dt", {}, group.label),
      node("dd", {}, node("strong", {}, withUnit(group.value, finding.unit)),
        node("small", { class: "muted" }, `${group.days} days`))));
    return card(finding.title, node("dl", { class: "insight-groups" }, ...groups));
  });
  const alerts = button(data.alerts ? "Pause Telegram alerts" : "Enable Telegram alerts", control =>
    save({ action: "insight_alerts", enabled: !data.alerts, revision: data.revision }, control));
  const method = "Comparisons use matched days and show the median for each group. A pattern needs at least 24 paired readings and must hold in both halves of the period. Unrecorded habits and incomplete meal days are excluded where relevant.";
  content.replaceChildren(heading("Insights", range, button("Charts", () => showInsights(false))),
    node("div", { class: "stack" },
      card("Telegram alerts", muted("At most one new insight per week."), node("div", { class: "actions" }, alerts)),
      ...(findings.length ? findings : [card("Patterns", empty("No consistent pattern with enough recorded data yet."))]),
      muted(method + " These comparisons show associations only.")));
}

function flashcardPanel(plan) {
  const title = "Pending flashcards";
  if (plan.status === "disconnected") return card(title, empty("Spaced Sets is not connected."));
  if (plan.status === "unavailable") return card(title, empty("Couldn’t load Spaced Sets. Try Refresh."));
  if (plan.status === "setup") return card(title, link("Set up Spaced Sets", plan.url));
  const items = plan.items.map(item => row(item.title, [
    item.source, item.unseen ? "New" : "Review", `${item.low}–${item.high} min`,
  ].filter(Boolean).join(" · ")));
  return card(title, muted(`${plan.due} reviews due · ${plan.unseen} unseen`),
    ...items, items.length ? null : empty("No cards left in today’s plan."),
    node("div", { class: "actions study-links" }, externalLink("Today’s plan", plan.url), externalLink("All due", plan.all_url)));
}

function renderFoods({ foods, labels }) {
  const saved = foods.map(food => {
    const nutrition = [
      [food.kcal, "kcal"], [food.protein, "g protein"], [food.carbs, "g carbs"],
      [food.fat, "g fat"], [food.fiber, "g fiber"],
    ].filter(([value]) => value != null).map(([value, unit]) => withUnit(value, unit));
    return row(food.name, node("span", {}, ["Per " + withUnit(food.amount, food.unit), ...nutrition].join(" · "),
      food.sources.length ? node("span", { class: "food-sources" }, ...food.sources.map(source =>
        source.url ? externalLink(source.name, source.url, "source-link") : node("span", {}, source.name))) : null));
  });
  const recent = labels.map(label => row(label.name,
    `${label.meal} · ${shortDate.format(dateOnly(label.day))}`,
    label.url ? externalLink("View label", label.url) : null));
  content.replaceChildren(heading("Foods", ""),
    node("div", { class: "stack" },
      saved.length ? card("Saved foods", ...saved) : null,
      recent.length ? card("Nutrition labels from meal logs", ...recent) : null,
      saved.length || recent.length ? null : empty("Saved foods and nutrition labels from your meal logs will appear here.")));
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
  content.replaceChildren(heading("Agenda", ""),
    node("div", { class: "layout" },
      node("div", { class: "stack" }, flashcardPanel(data.flashcards),
        card("Commitments", ...(commitments.length ? commitments : [empty("All caught up.")])),
        card("Reminders", ...(reminders.length ? reminders : [empty("No reminders scheduled.")]))),
      node("div", { class: "stack" }, card("Goals", ...(goals.length ? goals : [empty("No active goals.")])),
        card("Meal check-ins", schedule))));
}

function openMemoryDialog(item, forget) {
  memoryEdit = { item, forget };
  document.querySelector("#memory-title").textContent = forget ? "Forget memory?" : "Correct memory";
  document.querySelector("#memory-description").textContent = forget
    ? `Remove “${item.title}” from Budugu’s active memory. Audit history and past chats retain their records.`
    : item.title;
  document.querySelector("#memory-value-label").hidden = forget;
  memoryValue.required = !forget;
  memoryValue.disabled = forget;
  memoryValue.maxLength = item.kind === "fact" ? 500 : 2000;
  memoryValue.value = forget ? "" : item.value;
  memorySubmit.textContent = forget ? "Forget" : "Save correction";
  memorySubmit.className = forget ? "secondary danger" : "primary";
  memoryError.hidden = true;
  memoryDialog.showModal();
  if (forget) document.querySelector("#close-memory").focus();
}

document.querySelector("#close-memory").addEventListener("click", () => memoryDialog.close());
document.querySelector("#memory-form").addEventListener("submit", event => {
  event.preventDefault();
  const { item, forget } = memoryEdit;
  save({ action: forget ? "forget_memory" : "correct_memory", id: item.id, kind: item.kind,
    revision: item.revision, ...(forget ? {} : { value: memoryValue.value.trim() }) }, memorySubmit, memoryError);
});

function renderMemory({ items }) {
  const search = node("input", { type: "search", "aria-label": "Search memories", placeholder: "Search memories",
    value: state.memoryQuery });
  const list = node("div", { class: "stack" });
  function filter() {
    state.memoryQuery = search.value;
    const query = search.value.trim().toLocaleLowerCase();
    const groups = [
      ["Saved facts", "fact"],
      ["Learned preferences", "preference"],
    ];
    const shown = groups.map(([title, kind]) => {
      const matches = items.filter(item => item.kind === kind && [item.title, item.value, ...item.evidence]
        .some(value => value.toLocaleLowerCase().includes(query)));
      if (!matches.length) return null;
      return card(title, ...matches.map(item => {
        const source = [item.source, item.updated && shortDate.format(new Date(item.updated))].filter(Boolean).join(" · ");
        return row(item.title, node("span", {},
          node("span", { class: "memory-value" }, item.value),
          node("span", { class: "memory-source" }, source),
          item.evidence.length ? node("details", {},
            node("summary", {}, "Evidence"),
            node("ul", {}, ...item.evidence.map(entry => node("li", {}, entry)))) : null),
          node("div", { class: "actions" },
            button("Correct", () => openMemoryDialog(item, false)),
            button("Forget", () => openMemoryDialog(item, true), "text-button danger")), "memory-detail");
      }));
    }).filter(Boolean);
    list.replaceChildren(...(shown.length ? shown : [empty(query ? "No matching memories." : "No active memories saved.")]));
  }
  search.addEventListener("input", filter);
  filter();
  content.replaceChildren(heading("Memory", "Facts and preferences saved in Budugu.", search), list);
}

function navigateDate(day) {
  if (state.weekly) state.week = day;
  else state.date = day;
  showNotice("");
  load();
}

function selectView(view) {
  state.view = view;
  if (view === "history") {
    state.date = "";
    state.weekly = false;
    state.week = "";
  }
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
    const body = view === "history" && state.weekly ? { view: "weekly", day: state.week }
      : view === "history" ? { view, day: state.date }
      : view === "trends" ? (state.insights ? { view: "insights" } : { view, days: state.period })
      : { view: view === "today" ? "day" : view };
    const data = await api(body, controller.signal);
    if (controller.signal.aborted) return;
    if (body.view === "weekly") renderWeekly(data);
    else if (view === "agenda") renderAgenda(data);
    else if (body.view === "insights") renderInsights(data);
    else if (view === "trends") renderTrends(data);
    else if (view === "foods") renderFoods(data);
    else if (view === "memory") renderMemory(data);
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

async function refreshDashboard(manual) {
  const label = refreshButton.textContent;
  refreshButton.disabled = true;
  if (manual) {
    refreshButton.textContent = "Refreshing…";
    showNotice("");
  }
  try {
    const result = await api({ view: "refresh" });
    if (manual || result.updated) await load();
    if (manual) showNotice(result.message, result.updated);
  } catch (error) {
    if (manual) showNotice(error.message);
  } finally {
    refreshButton.textContent = label;
    refreshButton.disabled = false;
  }
}

async function openDashboard() {
  if (refreshButton.disabled) return;
  refreshButton.disabled = true;
  showNotice("");
  await load();
  await refreshDashboard(false);
}

for (const tab of document.querySelectorAll("nav button")) tab.addEventListener("click", () => selectView(tab.dataset.view));
refreshButton.addEventListener("click", () => refreshDashboard(true));
telegram?.onEvent("activated", openDashboard);
if (localPreview) document.querySelector(".brand").append(node("small", { class: "muted" }, "demo"));
openDashboard();
