import { api } from "./api.js";
import { app, dayPrefix, pad2, text, weatherIcon } from "./state.js";
import {
  button, els, fieldWrap, h, infoBox, panelHead, pill, showToast, updateEditActions,
} from "./ui.js";

/* 日程页签：默认/全量阅读态与编辑态。 */

const DAILY_ROWS = [
  [
    ["season", "季节"],
    ["holiday", "节日"],
    ["weather_summary", "天气概况"],
  ],
  [
    ["schedule_summary", "日程概况"],
    ["style_summary", "穿搭风格"],
  ],
];

const CLOCK_RE = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/;

let draft = null;
let baseDraft = "";
let invalid = new Map();
let scheduleError = "";
export let dirty = false;

export function render() {
  if (app.editing) {
    return renderScheduleEditor();
  }
  return app.mode === "full" ? renderScheduleFull() : renderScheduleDefault();
}

export function beginEdit() {
  draft = normalizeDraft(app.payload.state);
  baseDraft = JSON.stringify(draft);
}

export function discard() {
  draft = null;
  baseDraft = "";
  invalid.clear();
  scheduleError = "";
  dirty = false;
}

export function renderActions() {
  updateEditActions(dirty, dirty && !invalid.size && !scheduleError);
}

function dayScheduleTitle() {
  return dayPrefix() + " · 日程";
}

function renderScheduleDefault() {
  const view = app.botView || {};
  if (!view.has_state) {
    if (app.payload && app.payload.is_tomorrow) {
      return emptyCard(
        "🌅",
        "明天尚未生成日程",
        "生成后即可查看，天气可提前在「天气」页签预设。"
      );
    }
    if (app.payload && app.payload.is_today) {
      return emptyCard(
        "🕰️",
        "今天还没有生成日程",
        "等待自动生成，或执行 /dls regen。"
      );
    }
    return emptyCard("🗓️", "该日期没有日程记录", "这个历史日期没有生成过快照。");
  }

  const panel = h("section", "panel panel--pad");
  const status = scheduleStatus();
  const headPills = [pill(status.label, status.tone)];
  if (view.current_time) {
    headPills.push(
      pill(
        "现在 " + view.current_time + (view.current_natural_slot ? " · " + view.current_natural_slot : ""),
        "ok"
      )
    );
  }
  panel.append(panelHead(null, dayScheduleTitle(), headPills));

  const daily = view.daily || {};
  let hasDaily = false;
  for (const row of DAILY_ROWS) {
    const items = [];
    for (const [key, label] of row) {
      if (key in daily) {
        items.push([label, daily[key]]);
      }
    }
    if (!items.length) {
      continue;
    }
    hasDaily = true;
    panel.append(dailyGrid(items));
  }
  if (!hasDaily) {
    panel.append(infoBox("当前配置对 Bot 隐藏了全部日级概况。"));
  }

  const slices = Array.isArray(view.slices) ? view.slices : [];
  panel.append(sectionTitle("当前行为", "共 " + slices.length + " 段"));
  if (slices.length) {
    panel.append(sliceList(slices, { showSlot: false }));
  } else {
    panel.append(infoBox("当前时间范围内没有可展示的切片。"));
  }

  if (view.preview_text) {
    panel.append(rawPreview(view.preview_text));
  }
  return panel;
}

function renderScheduleFull() {
  const payload = app.payload;
  const state = payload && payload.state;
  if (!state) {
    if (payload && payload.is_tomorrow) {
      return emptyCard("🌅", "明天尚未生成日程", "底层快照尚未生成。");
    }
    if (payload && payload.is_today) {
      return emptyCard("🕰️", "今天还没有生成日程", "等待自动生成，或执行 /dls regen。");
    }
    return emptyCard("🗄️", "该日期没有底层数据", "这个历史日期没有生成过快照。");
  }

  const panel = h("section", "panel panel--pad");
  panel.append(
    panelHead(null, dayScheduleTitle(), [
      app.payload && app.payload.is_history ? pill("历史 · 只读", "muted") : null,
      pill("共 " + state.timeline.length + " 段", "muted"),
    ])
  );

  const plans = Array.isArray(state.active_plans) ? state.active_plans : [];
  for (const row of DAILY_ROWS) {
    panel.append(dailyGrid(row.map(([key, label]) => [label, state[key]])));
  }
  if (plans.length) {
    const planTags = h("div", "chips");
    for (const plan of plans) {
      planTags.append(h("span", "chip", plan.title));
    }
    panel.append(sectionTitle("当日生效规划", plans.length + " 条"));
    panel.append(planTags);
  }

  panel.append(sectionTitle("完整时间线", "共 " + state.timeline.length + " 段"));
  if (state.timeline.length) {
    const rows = state.timeline.map((entry) => ({
      ...entry,
      natural_slot: slotNameFor(entry),
    }));
    panel.append(sliceList(rows));
  } else {
    panel.append(infoBox("时间线为空。", "error"));
  }
  return panel;
}

function scheduleStatus() {
  if (app.loading) {
    return { label: "读取中…", tone: "muted" };
  }
  if (!app.payload) {
    return { label: "读取失败", tone: "danger" };
  }
  if (app.payload.generating) {
    return { label: "正在生成…", tone: "warn" };
  }
  if (app.payload.is_tomorrow) {
    return { label: "明天 · 尚未生成", tone: "warn" };
  }
  if (app.payload.is_today) {
    if (app.payload.state) {
      const editable = Boolean(app.payload.editable);
      return {
        label: "今天 · " + (editable ? "可编辑" : "只读"),
        tone: editable ? "ok" : "warn",
      };
    }
    return { label: "今日尚未生成", tone: "muted" };
  }
  if (app.payload.is_history) {
    return { label: "历史 · 只读", tone: "muted" };
  }
  return { label: "未知日期", tone: "muted" };
}

function emptyCard(mark, title, desc) {
  const wrap = h("div", "panel empty");
  wrap.append(h("span", "empty__mark", mark), h("h2", "", title));
  if (desc) {
    wrap.append(h("p", "", desc));
  }
  return wrap;
}

function sectionTitle(title, meta) {
  const row = h("div", "section-title");
  row.append(h("h3", "", title));
  if (meta) {
    row.append(h("span", "meta", meta));
  }
  return row;
}

function dailyGrid(items) {
  const grid = h("div", "daily-grid");
  if (items.length === 3) {
    grid.classList.add("daily-grid--three");
  } else if (items.length === 2) {
    grid.classList.add("daily-grid--two");
  }
  for (const [label, value] of items) {
    const cell = h("div", "daily-cell");
    cell.append(
      h("span", "daily-cell__label", label),
      h("p", "daily-cell__value", text(value) || "无")
    );
    grid.append(cell);
  }
  return grid;
}

function tag(label, value) {
  const node = h("span", "tag");
  node.append(h("span", "tag__label", label), h("span", "tag__value", text(value)));
  return node;
}

function weatherTag(weather) {
  const node = h("span", "slice__weather");
  const icon = weather.icon || weatherIcon(weather.condition);
  const bits = [icon, text(weather.condition) || "未知"];
  if (weather.temperature !== undefined && weather.temperature !== null) {
    bits.push(text(weather.temperature) + "℃");
  }
  if (weather.precipitation && weather.precipitation !== "无") {
    bits.push(text(weather.precipitation));
  }
  node.textContent = bits.join(" ");
  return node;
}

function sliceCard(row, options) {
  const opts = options || {};
  const card = h("article", "slice" + (row.is_current ? " is-current" : ""));
  const head = h("div", "slice__head");
  head.append(h("span", "slice__time", text(row.start) + " — " + text(row.end)));
  const slot = text(row.natural_slot) || slotNameFor(row);
  if (opts.showSlot !== false && slot) {
    head.append(h("span", "slice__slot", slot));
  }
  if (row.is_idle) {
    head.append(h("span", "badge badge--ghost", "空闲"));
  }
  card.append(head);
  card.append(h("p", "slice__schedule", text(row.schedule) || "（无描述）"));
  const meta = h("div", "slice__meta");
  if (row.outfit) {
    meta.append(tag("穿搭", row.outfit));
  }
  for (const field of (app.meta && app.meta.optional_fields) || []) {
    if (row[field.key]) {
      meta.append(tag(field.label, row[field.key]));
    }
  }
  if (row.weather) {
    meta.append(weatherTag(row.weather));
  }
  if (meta.childElementCount) {
    card.append(meta);
  }
  return card;
}

function sliceList(rows, options) {
  const wrap = h("div", "slice-list");
  for (const row of rows) {
    wrap.append(sliceCard(row, options));
  }
  return wrap;
}

function rawPreview(value) {
  const details = h("details", "raw-preview");
  details.append(h("summary", "", "查看原始 <life_state> 注入文本"));
  const pre = h("pre", "");
  pre.textContent = text(value) || "（当前没有注入文本）";
  details.append(pre);
  return details;
}

function minutesToClock(minutes) {
  if (minutes >= 1440) {
    return "24:00";
  }
  return pad2(Math.floor(minutes / 60)) + ":" + pad2(minutes % 60);
}

function intervalFor(entry) {
  if (!entry || !CLOCK_RE.test(text(entry.start))) {
    return null;
  }
  const start = Number(entry.start.slice(0, 2)) * 60 + Number(entry.start.slice(3));
  if (text(entry.end) === "24:00") {
    return [start, 1440];
  }
  if (!CLOCK_RE.test(text(entry.end))) {
    return null;
  }
  const end = Number(entry.end.slice(0, 2)) * 60 + Number(entry.end.slice(3));
  return end > start ? [start, end] : null;
}

function slotNameFor(entry) {
  if (!app.meta) {
    return "";
  }
  const bounds = intervalFor(entry);
  if (!bounds) {
    return "";
  }
  let label = "";
  let best = 0;
  for (const slot of app.meta.natural_slots) {
    const overlap =
      Math.min(bounds[1], slot.end_minute) - Math.max(bounds[0], slot.start_minute);
    if (overlap > best) {
      label = slot.name;
      best = overlap;
    }
  }
  return label;
}

function normalizeClock(value, allowEnd) {
  const raw = text(value).trim();
  if (allowEnd && raw === "24:00") {
    return raw;
  }
  let match = /^(\d{1,2}):(\d{2})$/.exec(raw);
  if (!match) {
    match = /^(\d{3,4})$/.exec(raw);
    if (match) {
      const digits = match[1].padStart(4, "0");
      match = [match[0], digits.slice(0, 2), digits.slice(2)];
    }
  }
  if (!match) {
    return "";
  }
  const hours = Number(match[1]);
  const mins = Number(match[2]);
  if (hours > 23 || mins > 59) {
    return "";
  }
  return pad2(hours) + ":" + pad2(mins);
}

function normalizeDraft(source) {
  const timeline = Array.isArray(source && source.timeline)
    ? source.timeline.map((item) => {
        const entry = {
          start: text(item.start),
          end: text(item.end),
          schedule: text(item.schedule),
          outfit: text(item.outfit),
        };
        for (const field of (app.meta && app.meta.optional_fields) || []) {
          entry[field.key] = text(item[field.key]);
        }
        return entry;
      })
    : [];
  return {
    date: text(source && source.date),
    holiday: text(source && source.holiday) || "无",
    schedule_summary: text(source && source.schedule_summary),
    style_summary: text(source && source.style_summary),
    weather_summary: text(source && source.weather_summary),
    season: text(source && source.season),
    generated_at: text(source && source.generated_at),
    timeline,
  };
}

function validateSchedule() {
  const errors = new Map();
  if (!draft) {
    return { errors, error: "" };
  }
  const rows = draft.timeline;
  if (!rows.length) {
    return { errors, error: "至少需要一个时段。" };
  }
  let previous = null;
  rows.forEach((entry, index) => {
    const bounds = intervalFor(entry);
    if (!bounds) {
      errors.set(
        index,
        "请填写有效的开始与结束时间，结束须晚于开始（24:00 可作为终点）。"
      );
      previous = null;
      return;
    }
    if (previous && bounds[0] < previous.bounds[1]) {
      errors.set(
        index,
        bounds[0] < previous.bounds[0]
          ? "顺序错乱：开始时间早于上一段（" + previous.entry.start + "）。"
          : "与上一段（" +
              previous.entry.start +
              " — " +
              previous.entry.end +
              "）时间重叠。"
      );
    }
    previous = { bounds, entry };
  });
  return { errors, error: "" };
}

function touchSchedule() {
  const result = validateSchedule();
  invalid = result.errors;
  scheduleError = result.error;
  dirty = Boolean(draft) && JSON.stringify(draft) !== baseDraft;
  refreshScheduleErrors();
  renderActions();
}

function refreshScheduleErrors() {
  const form = els.schedulePanel.querySelector(".schedule-editor");
  if (!form) {
    return;
  }
  form.querySelectorAll(".slot").forEach((card) => {
    const index = Number(card.dataset.index);
    const message = invalid.get(index) || "";
    card.classList.toggle("is-invalid", Boolean(message));
    const error = card.querySelector(".slot__error");
    if (error) {
      error.textContent = message;
      error.hidden = !message;
    }
    const label = card.querySelector(".slot__slotname");
    if (label) {
      const entry = draft && draft.timeline[index];
      label.textContent = entry ? slotNameFor(entry) || "—" : "—";
    }
  });
  const global = form.querySelector(".editor-error");
  if (global) {
    global.textContent = scheduleError;
    global.hidden = !scheduleError;
  }
}

function timeInput(entry, key) {
  const input = document.createElement("input");
  input.type = "text";
  input.inputMode = "numeric";
  input.maxLength = 5;
  input.placeholder = "HH:MM";
  input.autocomplete = "off";
  input.spellcheck = false;
  input.value = entry[key] || "";
  input.setAttribute("aria-label", key === "start" ? "开始时间" : "结束时间");
  input.addEventListener("input", () => {
    entry[key] = input.value;
    touchSchedule();
  });
  input.addEventListener("blur", () => {
    const normalized = normalizeClock(input.value, key === "end");
    if (normalized && normalized !== input.value) {
      input.value = normalized;
      entry[key] = normalized;
      touchSchedule();
    }
  });
  return input;
}

function timelineRow(entry, index, total) {
  const card = h("article", "slot");
  card.dataset.index = String(index);
  const head = h("div", "slot__head");
  head.append(h("span", "slot__index", pad2(index + 1)));

  const startField = fieldWrap("开始时间", timeInput(entry, "start"), "slot__time");
  const endField = fieldWrap("结束时间", timeInput(entry, "end"), "slot__time");
  head.append(startField, h("span", "slot__dash", "—"), endField);
  head.append(h("span", "slot__slotname", slotNameFor(entry) || "—"));

  const tools = h("div", "slot__tools");
  tools.append(
    button("↑", "slot__tool", () => moveEntry(index, -1), "上移"),
    button("↓", "slot__tool", () => moveEntry(index, 1), "下移"),
    button("✕", "slot__tool", () => removeEntry(index), "删除")
  );
  tools.children[0].disabled = index === 0;
  tools.children[1].disabled = index === total - 1;
  head.append(tools);
  card.append(head);

  const body = h("div", "slot__body");
  const schedule = document.createElement("textarea");
  schedule.rows = 2;
  schedule.maxLength = app.meta.limits.long_text;
  schedule.value = entry.schedule;
  schedule.placeholder = "例如：在实验室整理数据";
  schedule.addEventListener("input", () => {
    entry.schedule = schedule.value;
    touchSchedule();
  });
  body.append(fieldWrap("日程", schedule, "field--wide"));

  const outfit = document.createElement("textarea");
  outfit.rows = 2;
  outfit.maxLength = app.meta.limits.long_text;
  outfit.value = entry.outfit;
  outfit.placeholder = "例如：米色针织衫与牛仔裤";
  outfit.addEventListener("input", () => {
    entry.outfit = outfit.value;
    touchSchedule();
  });
  body.append(fieldWrap("穿搭", outfit, "field--wide"));
  card.append(body);

  const optional = h("div", "slot__optional");
  for (const field of app.meta.optional_fields) {
    const input = document.createElement("input");
    input.type = "text";
    input.maxLength = app.meta.limits.long_text;
    input.value = entry[field.key] || "";
    input.placeholder = field.label;
    input.addEventListener("input", () => {
      entry[field.key] = input.value;
      touchSchedule();
    });
    optional.append(fieldWrap(field.icon + " " + field.label, input));
  }
  if (optional.childElementCount) {
    card.append(optional);
  }

  const error = h("p", "slot__error", "");
  error.hidden = true;
  card.append(error);
  return card;
}

function renderScheduleEditor() {
  if (!draft) {
    return emptyCard("✏️", "没有可编辑的日程", "今天还没有生成生活状态快照。");
  }
  const form = document.createElement("form");
  form.className = "panel panel--pad schedule-editor";
  form.id = "scheduleForm";

  form.append(
    panelHead(null, "编辑今天的日程", [pill("编辑中", "warn")], [els.dirtyPill])
  );

  const hint = h(
    "p",
    "hint",
    "24 小时制，结束时间可填 24:00。"
  );
  form.append(hint);

  const grid = h("div", "form-grid");
  const holiday = document.createElement("input");
  holiday.type = "text";
  holiday.maxLength = app.meta.limits.short_text;
  holiday.value = draft.holiday;
  holiday.addEventListener("input", () => {
    draft.holiday = holiday.value;
    touchSchedule();
  });
  grid.append(fieldWrap("节日", holiday, "field--small"));

  const summary = document.createElement("textarea");
  summary.rows = 2;
  summary.maxLength = app.meta.limits.long_text;
  summary.value = draft.schedule_summary;
  summary.addEventListener("input", () => {
    draft.schedule_summary = summary.value;
    touchSchedule();
  });
  grid.append(fieldWrap("今日概况", summary));

  const style = document.createElement("textarea");
  style.rows = 2;
  style.maxLength = app.meta.limits.long_text;
  style.value = draft.style_summary;
  style.addEventListener("input", () => {
    draft.style_summary = style.value;
    touchSchedule();
  });
  grid.append(fieldWrap("穿搭风格", style));
  form.append(grid);

  const actions = h("div", "panel__actions editor-actions");
  actions.append(
    button("添加时段", "btn btn--ghost btn--sm", addEntry),
    button("按时间排序", "btn btn--ghost btn--sm", sortEntries)
  );
  form.append(sectionTitle("时间线", draft.timeline.length + " 段"), actions);

  const list = h("div", "timeline");
  draft.timeline.forEach((entry, index) => {
    list.append(timelineRow(entry, index, draft.timeline.length));
  });
  form.append(list);

  const error = h("p", "editor-error", scheduleError);
  error.hidden = !scheduleError;
  form.append(error);

  return form;
}

function refreshTimeline() {
  touchSchedule();
  els.schedulePanel.replaceChildren(renderScheduleEditor());
}

function addEntry() {
  if (!draft) {
    return;
  }
  const last = draft.timeline[draft.timeline.length - 1];
  const bounds = intervalFor(last);
  const startMinute = bounds ? bounds[1] : 8 * 60;
  const start = Math.min(startMinute, 23 * 60);
  const end = Math.min(start + 60, 24 * 60);
  draft.timeline.push({
    start: minutesToClock(start),
    end: minutesToClock(end),
    schedule: "",
    outfit: last ? last.outfit : "",
    ...Object.fromEntries(
      (app.meta.optional_fields || []).map((field) => [field.key, ""])
    ),
  });
  refreshTimeline();
}

function removeEntry(index) {
  if (!draft) {
    return;
  }
  draft.timeline.splice(index, 1);
  refreshTimeline();
}

function moveEntry(index, delta) {
  if (!draft) {
    return;
  }
  const target = index + delta;
  if (target < 0 || target >= draft.timeline.length) {
    return;
  }
  const [entry] = draft.timeline.splice(index, 1);
  draft.timeline.splice(target, 0, entry);
  refreshTimeline();
}

function sortEntries() {
  if (!draft) {
    return;
  }
  draft.timeline.sort((left, right) => {
    const a = intervalFor(left);
    const b = intervalFor(right);
    if (!a && !b) {
      return 0;
    }
    if (!a) {
      return 1;
    }
    if (!b) {
      return -1;
    }
    return a[0] - b[0];
  });
  refreshTimeline();
}

export function save() {
  if (!app.payload.editable) {
    showToast("当前日程不可编辑。", true);
    return;
  }
  const result = validateSchedule();
  invalid = result.errors;
  scheduleError = result.error;
  if (result.errors.size || result.error) {
    refreshScheduleErrors();
    renderActions();
    showToast(
      result.error || result.errors.values().next().value,
      true
    );
    return;
  }
  const timeline = draft.timeline.map((entry) => {
    const row = {
      start: entry.start.trim(),
      end: entry.end.trim(),
      schedule: entry.schedule,
      outfit: entry.outfit,
    };
    for (const field of app.meta.optional_fields) {
      row[field.key] = entry[field.key] || "";
    }
    return row;
  });
  return api.saveSchedule({
    date: app.date,
    holiday: draft.holiday,
    schedule_summary: draft.schedule_summary,
    style_summary: draft.style_summary,
    timeline,
  });
}
