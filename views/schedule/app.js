import { api, connect } from "./api.js";
import { app, loadDay, shortDate } from "./state.js";
import {
  askConfirm, bindConfirm, els, explainErrorMessage, settleConfirm, showError, showToast,
} from "./ui.js";
import { bindCalendar, openCalendar, renderCalendar } from "./calendar.js";
import * as schedule from "./schedule.js";
import * as plans from "./plans.js";
import * as weather from "./weather.js";
import * as customization from "./customization.js";

const panels = { schedule, plans, weather };
const containers = {
  schedule: els.schedulePanel,
  plans: els.plansPanel,
  weather: els.weatherPanel,
};
let modeBeforeEdit;

async function boot() {
  try {
    await connect(applyContext);
    app.meta = await api.meta();
    bindEvents();
    await load(null);
  } catch (error) {
    showError(explainErrorMessage(error.message));
    renderAll();
  }
}

async function load(date) {
  showError("");
  const pending = loadDay(date);
  renderChrome();
  renderSection();
  try {
    if (!(await pending)) {
      return;
    }
  } catch (error) {
    showError(explainErrorMessage(error.message));
  }
  renderAll();
}

/* ------------------------------------------------------------------ */
/* 顶栏与控制栏                                                        */
/* ------------------------------------------------------------------ */

function applyContext(context) {
  const dark = Boolean(context && context.isDark);
  document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
  if (context && context.pageTitle) {
    document.title = context.pageTitle;
  }
}

function editCapability() {
  if (!app.payload) {
    return { allowed: false, reason: "正在读取日程" };
  }
  if (app.tab === "plans") {
    return { allowed: true, reason: "" };
  }
  const payload = app.payload;
  if (app.tab === "weather") {
    if (payload.is_history) {
      return { allowed: false, reason: "历史日期只读" };
    }
    if (!payload.weather_editable) {
      return {
        allowed: false,
        reason: payload.generating ? "正在生成，请稍后再试" : "当前天气不可编辑",
      };
    }
    return { allowed: true, reason: "" };
  }
  if (payload.is_tomorrow) {
    return { allowed: false, reason: "明天尚未生成日程，无法编辑" };
  }
  if (payload.is_history) {
    return { allowed: false, reason: "历史日期只读" };
  }
  if (!payload.state) {
    return { allowed: false, reason: "今天还没有生成日程" };
  }
  if (!payload.editable) {
    return {
      allowed: false,
      reason: payload.generating ? "正在生成，请稍后再试" : "当前日程不可编辑",
    };
  }
  return { allowed: true, reason: "" };
}

function renderChrome() {
  document.querySelectorAll("[data-section]").forEach((node) => {
    const active = node.dataset.section === app.section;
    node.classList.toggle("is-active", active);
    if (active) {
      node.setAttribute("aria-current", "page");
    } else {
      node.removeAttribute("aria-current");
    }
  });

  els.sideToday.textContent = app.today ? shortDate(app.today) : "—";
  els.sideMeta.textContent = app.payload
    ? "可用记录 " + app.available.size + " 天"
    : "读取中…";

  const custom = app.section === "custom";
  els.heroTitle.textContent = custom ? "生成定制" : "日程状态";
  els.scheduleSection.hidden = custom;
  els.customSection.hidden = !custom;
  els.refreshBtn.disabled = app.loading || app.saving;

  if (custom) {
    return;
  }
  renderControlbar();
}

function renderControlbar() {
  const payload = app.payload;
  const editable = app.editing;
  const history = Boolean(payload && payload.is_history);
  const capability = editCapability();

  els.modeSwitch.querySelectorAll("[data-mode]").forEach((node) => {
    const active = node.dataset.mode === app.mode;
    node.classList.toggle("is-active", active);
    node.disabled = editable || app.saving || history;
    node.setAttribute("aria-pressed", String(active));
    node.title = editable
      ? "编辑中已锁定为全量视角"
      : history
        ? "历史日期仅支持全量视角"
        : "";
  });

  els.tabSwitch.querySelectorAll("[data-tab]").forEach((node) => {
    const active = node.dataset.tab === app.tab;
    node.classList.toggle("is-active", active);
    node.setAttribute("aria-pressed", String(active));
    node.disabled = app.saving;
  });

  els.dateLabel.textContent = app.date || "—";
  els.prevBtn.disabled = app.loading || app.saving || !app.date;
  els.nextBtn.disabled =
    app.loading ||
    app.saving ||
    !app.tomorrow ||
    !app.date ||
    app.date >= app.tomorrow;
  els.todayBtn.disabled = app.loading || app.saving || app.date === app.today;
  els.dateBtn.disabled = app.loading || app.saving;

  els.editIdle.hidden = editable;
  els.editActive.hidden = !editable;
  els.editBtn.disabled = !capability.allowed || app.loading;
  els.editBtn.title = capability.reason || "编辑当前页签";

  els.saveBtn.textContent = app.saving ? "保存中…" : "保存";
  els.cancelBtn.disabled = app.saving;
  if (editable) {
    panels[app.tab].renderActions();
  } else {
    els.dirtyPill.hidden = true;
  }
}

/* ------------------------------------------------------------------ */
/* 主渲染                                                              */
/* ------------------------------------------------------------------ */

function renderAll() {
  renderChrome();
  renderSection();
  renderCalendar();
}

function renderSection() {
  if (app.section === "custom") {
    customization.render();
    return;
  }
  for (const [key, node] of Object.entries(containers)) {
    node.hidden = key !== app.tab;
  }
  els.loadingState.hidden = !app.loading;
  const target = containers[app.tab];
  if (app.loading) {
    target.replaceChildren();
  } else {
    target.replaceChildren(panels[app.tab].render());
  }
}

/* ------------------------------------------------------------------ */
/* 编辑态与导航守卫                                                    */
/* ------------------------------------------------------------------ */

function exitEditing() {
  panels[app.tab].discard();
  app.editing = false;
  app.mode = modeBeforeEdit;
}

async function enterEditing() {
  if (app.editing || app.saving) {
    return;
  }
  const capability = editCapability();
  if (!capability.allowed) {
    showToast(capability.reason || "当前不可编辑。", true);
    return;
  }
  try {
    await panels[app.tab].beginEdit(load);
  } catch (error) {
    showError(explainErrorMessage(error.message));
    return;
  }
  modeBeforeEdit = app.mode;
  app.mode = "full";
  app.editing = true;
  showError("");
  renderAll();
}

async function saveCurrent() {
  if (app.saving) {
    return;
  }
  if (app.section === "custom") {
    await customization.save();
    renderChrome();
    return;
  }
  if (!app.editing) {
    return;
  }
  if (app.tab === "plans") {
    if (await plans.save()) {
      exitEditing();
      renderAll();
    }
    return;
  }
  const isWeather = app.tab === "weather";
  try {
    const request = panels[app.tab].save();
    if (!request) {
      return;
    }
    app.saving = true;
    showError("");
    renderChrome();
    const result = await request;
    app.saving = false;
    exitEditing();
    await load(app.date);
    showToast(result?.message || (isWeather ? "天气已保存。" : "日程已保存。"));
  } catch (error) {
    app.saving = false;
    showError(explainErrorMessage(error.message));
    showToast(isWeather ? "天气保存失败。" : "保存失败，请检查输入。", true);
    renderChrome();
  }
}

async function guardEditing(reason) {
  if (!app.editing) {
    return true;
  }
  if (
    panels[app.tab].dirty &&
    !(await askConfirm("有未保存的修改，确定" + reason + "并放弃吗？", "放弃修改"))
  ) {
    return false;
  }
  exitEditing();
  return true;
}

async function cancelEditing() {
  if (app.saving) {
    return;
  }
  if (panels[app.tab].dirty && !(await askConfirm("放弃未保存的修改？", "放弃修改"))) {
    return;
  }
  exitEditing();
  renderAll();
}

async function requestDate(date) {
  if (!date) {
    return;
  }
  const target =
    app.tomorrow && date > app.tomorrow ? app.tomorrow : date;
  openCalendar(false);
  if (target === app.date) {
    return;
  }
  if (!(await guardEditing("切换日期"))) {
    return;
  }
  await load(target);
}

async function switchMode(mode) {
  if (app.editing || app.saving || !mode || mode === app.mode) {
    return;
  }
  if (app.payload && app.payload.is_history) {
    app.mode = "full";
    renderAll();
    return;
  }
  app.mode = mode;
  renderAll();
}

async function switchTab(tab) {
  if (!tab || tab === app.tab || app.saving) {
    return;
  }
  if (!(await guardEditing("切换页签"))) {
    return;
  }
  app.tab = tab;
  showError("");
  renderAll();
}

async function switchSection(section) {
  if (!section || section === app.section || app.saving) {
    return;
  }
  if (app.section === "schedule") {
    if (!(await guardEditing("切换板块"))) {
      return;
    }
  } else if (!(await customization.guard())) {
    return;
  }
  app.section = section;
  openCalendar(false);
  showError("");
  if (section === "custom" && !customization.isLoaded()) {
    try {
      await customization.read();
    } catch (error) {
      showError(explainErrorMessage(error.message));
    }
  }
  renderAll();
}

async function refresh() {
  if (app.saving || app.loading) {
    return;
  }
  if (app.section === "custom") {
    if (!(await customization.guard())) {
      return;
    }
    try {
      await customization.read();
      showError("");
      renderAll();
      showToast("已刷新生成定制。");
    } catch (error) {
      showError(explainErrorMessage(error.message));
    }
    return;
  }
  if (!(await guardEditing("刷新"))) {
    return;
  }
  await load(app.date || null);
}

/* ------------------------------------------------------------------ */
/* 事件绑定与启动                                                      */
/* ------------------------------------------------------------------ */

function bindEvents() {
  els.sideNav.querySelectorAll("[data-section]").forEach((node) => {
    node.addEventListener("click", () => switchSection(node.dataset.section));
  });
  els.refreshBtn.addEventListener("click", refresh);
  bindCalendar(requestDate);
  bindConfirm();
  customization.bind(saveCurrent);

  els.modeSwitch.querySelectorAll("[data-mode]").forEach((node) => {
    node.addEventListener("click", () => switchMode(node.dataset.mode));
  });
  els.tabSwitch.querySelectorAll("[data-tab]").forEach((node) => {
    node.addEventListener("click", () => switchTab(node.dataset.tab));
  });
  els.editBtn.addEventListener("click", enterEditing);
  els.saveBtn.addEventListener("click", saveCurrent);
  els.schedulePanel.addEventListener("submit", (event) => {
    event.preventDefault();
    saveCurrent();
  });
  els.cancelBtn.addEventListener("click", cancelEditing);

  document.addEventListener("keydown", (event) => {
    if (!els.confirmDialog.hidden) {
      if (event.key === "Escape") {
        event.preventDefault();
        settleConfirm(false);
      }
      return;
    }
    if (event.key === "Escape") {
      if (!els.calendar.hidden) {
        openCalendar(false);
        return;
      }
      if (plans.closePlanForm()) {
        return;
      }
      if (app.editing && app.tab === "schedule") {
        cancelEditing();
        return;
      }
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      saveCurrent();
    }
  });
  window.addEventListener("beforeunload", (event) => {
    if ((app.editing && panels[app.tab].dirty) || customization.dirty) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
}

// The host appends the bridge SDK at the end of the document.
document.addEventListener("DOMContentLoaded", boot, { once: true });
