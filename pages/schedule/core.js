/* 核心：桥接、常量、页面状态、DOM 引用、通用工具与小组件。 */
let bridge = null;

// The host injects the bridge SDK at the end of <body>, after this script runs.
// Resolve it lazily from boot(), which waits for DOMContentLoaded.
function resolveBridge() {
  bridge = window.AstrBotPluginView || window.AstrBotPluginPage || null;
  return bridge;
}

const CONTENT_LABELS = {
  season: "季节",
  holiday: "节日",
  long_term_plans: "长期规划",
  schedule_summary: "日程概况",
  style_summary: "穿搭风格",
  weather: "天气",
  outfit: "穿搭",
  mood: "状态",
  location: "地点",
  note: "备注",
};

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

const SCOPE_LABELS = {
  current: "当前切片",
  prev_current: "上一段 + 当前",
  current_next: "当前 + 下一段",
  prev_current_next: "上一段 + 当前 + 下一段",
  full: "全天",
};

const SOURCE_LABELS = {
  none: "无",
  override: "手动覆写",
  generated: "自动生成",
  state: "当日快照",
};

const CLOCK_RE = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/;

const app = {
  meta: null,
  section: "schedule",
  tab: "schedule",
  mode: "default",
  modeBeforeEdit: "default",
  date: "",
  today: "",
  tomorrow: "",
  available: new Set(),
  payload: null,
  botView: null,
  loading: false,
  saving: false,
  loadToken: 0,
  editing: false,
  dirty: false,
  draft: null,
  baseDraft: "",
  invalid: new Map(),
  scheduleError: "",
  weatherDraft: [],
  baseWeather: "",
  weatherInvalid: new Set(),
  plans: { active: [], archived: [] },
  plansLoaded: false,
  planForm: null,
  planFormDirty: false,
  planError: "",
  planSaving: false,
  archiveOpen: false,
  custom: null,
  customBase: "",
  customDirty: false,
  customLoaded: false,
  calendarMonth: "",
  calendarOpen: false,
  toastTimer: 0,
  confirmResolver: null,
};

const els = {
  sideNav: document.getElementById("sideNav"),
  sideToday: document.getElementById("sideToday"),
  sideMeta: document.getElementById("sideMeta"),
  heroTitle: document.getElementById("heroTitle"),
  refreshBtn: document.getElementById("refreshBtn"),
  scheduleSection: document.getElementById("scheduleSection"),
  customSection: document.getElementById("customSection"),
  controlbar: document.getElementById("controlbar"),
  modeSwitch: document.getElementById("modeSwitch"),
  tabSwitch: document.getElementById("tabSwitch"),
  prevBtn: document.getElementById("prevBtn"),
  nextBtn: document.getElementById("nextBtn"),
  todayBtn: document.getElementById("todayBtn"),
  dateBtn: document.getElementById("dateBtn"),
  dateLabel: document.getElementById("dateLabel"),
  calendar: document.getElementById("calendar"),
  calTitle: document.getElementById("calTitle"),
  calGrid: document.getElementById("calGrid"),
  editIdle: document.getElementById("editIdle"),
  editActive: document.getElementById("editActive"),
  editBtn: document.getElementById("editBtn"),
  saveBtn: document.getElementById("saveBtn"),
  cancelBtn: document.getElementById("cancelBtn"),
  resetAutoBtn: document.getElementById("resetAutoBtn"),
  statusLine: document.getElementById("statusLine"),
  dirtyPill: document.getElementById("dirtyPill"),
  globalError: document.getElementById("globalError"),
  loadingState: document.getElementById("loadingState"),
  schedulePanel: document.getElementById("schedulePanel"),
  plansPanel: document.getElementById("plansPanel"),
  weatherPanel: document.getElementById("weatherPanel"),
  customForm: document.getElementById("customForm"),
  routineInput: document.getElementById("routineInput"),
  stylePreferencesInput: document.getElementById("stylePreferencesInput"),
  routineCount: document.getElementById("routineCount"),
  styleCount: document.getElementById("styleCount"),
  customSavedPill: document.getElementById("customSavedPill"),
  saveCustomBtn: document.getElementById("saveCustomBtn"),
  resetCustomBtn: document.getElementById("resetCustomBtn"),
  toast: document.getElementById("toast"),
  confirmDialog: document.getElementById("confirmDialog"),
  confirmMessage: document.getElementById("confirmMessage"),
  confirmOk: document.getElementById("confirmOk"),
  confirmCancel: document.getElementById("confirmCancel"),
};

/* ------------------------------------------------------------------ */
/* 通用工具                                                            */
/* ------------------------------------------------------------------ */

function text(value) {
  return value == null ? "" : String(value);
}

function clone(value) {
  return value == null ? null : JSON.parse(JSON.stringify(value));
}

function h(tag, className, value) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (value != null) {
    node.textContent = value;
  }
  return node;
}

function button(label, className, onClick, title) {
  const node = h("button", className, label);
  node.type = "button";
  if (title) {
    node.title = title;
  }
  node.addEventListener("click", onClick);
  return node;
}

function pad2(value) {
  return String(value).padStart(2, "0");
}

function snapshot(value) {
  return JSON.stringify(value);
}

function weekdayOf(iso) {
  const parts = text(iso).split("-").map(Number);
  if (parts.length !== 3 || parts.some((item) => Number.isNaN(item))) {
    return "";
  }
  const names = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  return names[new Date(Date.UTC(parts[0], parts[1] - 1, parts[2])).getUTCDay()];
}

function shortDate(iso) {
  const parts = text(iso).split("-");
  if (parts.length !== 3) {
    return text(iso);
  }
  return parts[1] + "-" + parts[2] + " " + weekdayOf(iso);
}

function shiftDate(iso, delta) {
  const parts = text(iso).split("-").map(Number);
  if (parts.length !== 3 || parts.some((item) => Number.isNaN(item))) {
    return iso;
  }
  const stamp = Date.UTC(parts[0], parts[1] - 1, parts[2]) + delta * 86400000;
  const value = new Date(stamp);
  return (
    value.getUTCFullYear() +
    "-" +
    pad2(value.getUTCMonth() + 1) +
    "-" +
    pad2(value.getUTCDate())
  );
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

function weatherIcon(condition) {
  const value = text(condition);
  if (app.meta && app.meta.weather_icons) {
    for (const key of Object.keys(app.meta.weather_icons)) {
      if (value.includes(key)) {
        return app.meta.weather_icons[key];
      }
    }
  }
  return "🌡️";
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

function dayPrefix() {
  if (!app.payload) {
    return "今日";
  }
  if (app.payload.is_today) {
    return "今日";
  }
  if (app.payload.is_tomorrow) {
    return "明日";
  }
  return "历史";
}

function dayWord() {
  if (!app.payload) {
    return "所选日期";
  }
  if (app.payload.is_today) {
    return "今天";
  }
  if (app.payload.is_tomorrow) {
    return "明天";
  }
  return "历史日期";
}

function sourceLabel() {
  return SOURCE_LABELS[text(app.payload && app.payload.weather_source)] || "无";
}

function visibleFields() {
  const fields =
    app.botView && Array.isArray(app.botView.content_fields)
      ? app.botView.content_fields
      : null;
  if (!fields) {
    return new Set(Object.keys(CONTENT_LABELS));
  }
  return new Set(fields);
}

/* ------------------------------------------------------------------ */
/* 弹窗、提示                                                          */
/* ------------------------------------------------------------------ */

function askConfirm(message, okLabel) {
  return new Promise((resolve) => {
    if (app.confirmResolver) {
      app.confirmResolver(false);
      app.confirmResolver = null;
    }
    app.confirmResolver = resolve;
    els.confirmMessage.textContent = message;
    els.confirmOk.textContent = okLabel || "确定";
    els.confirmDialog.hidden = false;
    window.setTimeout(() => els.confirmOk.focus(), 0);
  });
}

function settleConfirm(value) {
  const resolver = app.confirmResolver;
  app.confirmResolver = null;
  els.confirmDialog.hidden = true;
  if (resolver) {
    resolver(value);
  }
}

function showToast(message, isError) {
  if (!message) {
    return;
  }
  els.toast.textContent = message;
  els.toast.classList.toggle("toast--error", Boolean(isError));
  els.toast.hidden = false;
  window.clearTimeout(app.toastTimer);
  app.toastTimer = window.setTimeout(() => {
    els.toast.hidden = true;
  }, 3000);
}

function explainErrorMessage(message) {
  const value = text(message);
  if (value.includes("未找到该路由")) {
    return "插件后端接口还没有注册。通常是因为 AstrBot 仍在运行旧插件代码：请在「插件管理 → 动态生活状态」点击「重载」（不是刷新网页），然后刷新本页。";
  }
  return value || "操作失败，请稍后重试。";
}

function showError(message) {
  if (!message) {
    els.globalError.hidden = true;
    els.globalError.textContent = "";
    return;
  }
  els.globalError.textContent = message;
  els.globalError.hidden = false;
}

/* ------------------------------------------------------------------ */
/* 构建小组件                                                          */
/* ------------------------------------------------------------------ */

function pill(label, tone) {
  return h("span", "pill pill--" + (tone || "muted"), label);
}

function setPill(node, label, tone) {
  node.className = "pill pill--" + (tone || "muted");
  node.textContent = label;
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
  if (app.editing) {
    return { label: "编辑中 · " + dayWord(), tone: "warn" };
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

function panelHead(eyebrow, title, rightNodes) {
  const head = h("div", "panel__head");
  if (eyebrow || title) {
    const left = h("div", "panel__head-text");
    if (eyebrow) {
      left.append(h("p", "panel__eyebrow", eyebrow));
    }
    if (title) {
      left.append(h("h2", "", title));
    }
    head.append(left);
  }
  const right = h("div", "panel__actions");
  for (const node of rightNodes || []) {
    if (node) {
      right.append(node);
    }
  }
  if (right.childElementCount) {
    head.append(right);
  }
  return head;
}

function infoBox(message, tone) {
  return h("div", "alert alert--" + (tone || "info"), message);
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

function dailyGrid(items, extraClass) {
  const grid = h("div", "daily-grid" + (extraClass ? " " + extraClass : ""));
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

/* ------------------------------------------------------------------ */
/* 数据读取                                                            */
/* ------------------------------------------------------------------ */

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

function weatherDraftFrom(rows) {
  const map = new Map();
  for (const row of Array.isArray(rows) ? rows : []) {
    if (row && row.time) {
      map.set(row.time, row);
    }
  }
  return app.meta.natural_slots.map((slot) => {
    const row = map.get(slot.name) || {};
    const temp = Number(row.temperature);
    const probability = Number(row.precipitation_probability);
    return {
      time: slot.name,
      condition: text(row.condition) || "晴",
      temperature: Number.isFinite(temp) ? Math.round(temp) : 20,
      precipitation: text(row.precipitation) || "无",
      precipitation_probability: Number.isFinite(probability)
        ? Math.max(0, Math.min(100, Math.round(probability)))
        : 0,
      wind: text(row.wind),
    };
  });
}

function weatherSignature(rows) {
  return JSON.stringify(
    rows.map((row) => ({
      time: row.time,
      condition: row.condition,
      temperature: text(row.temperature),
      precipitation: row.precipitation,
      precipitation_probability: text(row.precipitation_probability),
      wind: row.wind,
    }))
  );
}

function resetDrafts() {
  const payload = app.payload;
  app.draft =
    payload && payload.state ? normalizeDraft(payload.state) : null;
  app.baseDraft = snapshot(app.draft);
  app.invalid = new Map();
  app.scheduleError = "";
  app.weatherDraft = weatherDraftFrom(payload ? payload.weather : []);
  app.baseWeather = weatherSignature(app.weatherDraft);
  app.weatherInvalid = new Set();
  app.dirty = false;
  app.planFormDirty = false;
  app.planError = "";
}

async function load(date) {
  if (!bridge || !app.meta) {
    return;
  }
  const token = ++app.loadToken;
  app.loading = true;
  showError("");
  renderChrome();
  renderSection();
  try {
    const params = date ? { date } : {};
    const [payloadResult, viewResult] = await Promise.allSettled([
      bridge.apiGet("schedule/state", params),
      bridge.apiGet("schedule/bot_view", params),
    ]);
    if (payloadResult.status !== "fulfilled") {
      throw payloadResult.reason;
    }
    const payload = payloadResult.value;
    const fallbackView = payload.bot_view || {
      time_scope: "current",
      content_fields: Object.keys(CONTENT_LABELS),
      slices: [],
      daily: {},
      has_state: Boolean(payload.state),
      preview_text: "",
    };
    const view =
      viewResult.status === "fulfilled" && viewResult.value
        ? viewResult.value
        : fallbackView;
    if (token !== app.loadToken) {
      return;
    }
    app.payload = payload;
    app.botView = view;
    const nextDate = text(payload.date) || app.today;
    const dateChanged = nextDate !== app.date;
    app.date = nextDate;
    app.today = text(payload.today) || app.today;
    app.tomorrow = text(payload.tomorrow) || shiftDate(app.today, 1);
    app.available = new Set(
      Array.isArray(payload.available_dates) ? payload.available_dates : []
    );
    app.calendarMonth = app.date.slice(0, 7);
    if (!app.editing) {
      if (payload.is_history) {
        app.mode = "full";
      } else if (dateChanged) {
        app.mode = "default";
      }
    }
    if (!app.editing) {
      resetDrafts();
    }
  } catch (error) {
    if (token === app.loadToken) {
      showError(explainErrorMessage(error && error.message));
      app.payload = null;
      app.botView = null;
    }
  } finally {
    if (token === app.loadToken) {
      app.loading = false;
      renderAll();
    }
  }
}

async function readPlans() {
  const data = await bridge.apiGet("plans/list");
  app.plans = {
    active: Array.isArray(data.active_plans) ? data.active_plans : [],
    archived: Array.isArray(data.archived_plans) ? data.archived_plans : [],
  };
  app.plansLoaded = true;
  if (data.today) {
    app.today = text(data.today);
  }
}

async function readCustom() {
  const data = await bridge.apiGet("customization/get");
  app.custom = {
    routine_skeleton: text(data.routine_skeleton),
    style_preferences: text(data.style_preferences),
  };
  app.customLoaded = true;
  app.customBase = snapshot(app.custom);
  app.customDirty = false;
  restoreCustomInputs();
}

function fitTextarea(node) {
  if (!node || !node.isConnected || node.offsetParent === null) {
    return;
  }
  node.style.height = "auto";
  node.style.height = node.scrollHeight + "px";
}

function fitCustomTextareas() {
  fitTextarea(els.routineInput);
  fitTextarea(els.stylePreferencesInput);
}

function restoreCustomInputs() {
  if (!app.custom) {
    return;
  }
  els.routineInput.value = app.custom.routine_skeleton;
  els.stylePreferencesInput.value = app.custom.style_preferences;
  app.customDirty = false;
  renderCustomState();
}
