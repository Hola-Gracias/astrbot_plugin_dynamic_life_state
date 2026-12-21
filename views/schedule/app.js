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
import * as settings from "./settings.js";

const forms = { custom: customization, settings };
let syncSchedule = false;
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

  const form = forms[app.section];
  const busy = app.loading || app.saving;
  const planning = app.editing && app.tab === "plans";
  els.heroTitle.textContent = { schedule: "日程状态", custom: "生成定制", settings: "配置" }[app.section];
  els.scheduleSection.hidden = Boolean(form);
  els.customSection.hidden = app.section !== "custom";
  els.settingsSection.hidden = app.section !== "settings";
  els.refreshBtn.disabled = busy;
  els.sideNav.inert = busy;
  els.editBtn.hidden = Boolean(form) || app.editing;
  els.saveBtn.hidden = !form && !app.editing;
  els.saveBtn.textContent = app.saving ? "保存中…" : "保存";
  els.cancelBtn.hidden = !form && (!app.editing || planning);
  els.cancelBtn.textContent = form ? "还原" : "取消";
  els.cancelBtn.disabled = busy;
  els.doneBtn.hidden = !planning;
  els.doneBtn.disabled = busy;
  els.dirtyPill.hidden = true;
  if (form) {
    els.customSection.inert = busy;
    els.settingsSection.inert = busy;
    form.render();
    return;
  }
  els.scheduleSection.inert = busy;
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

  els.editBtn.disabled = !capability.allowed || app.loading || app.saving;
  els.editBtn.title = capability.reason || "编辑当前页签";
  if (editable) panels[app.tab].renderActions();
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
  if (app.section !== "schedule") return;
  for (const [key, node] of Object.entries(containers)) {
    node.hidden = key !== app.tab;
  }
  els.loadingState.hidden = !app.loading;
  const target = containers[app.tab];
  if (app.loading) {
    target.replaceChildren();
  } else {
    target.replaceChildren(app.tab === "weather"
      ? weather.render(openWeatherPolicy, changeForecast)
      : panels[app.tab].render());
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
    app.loading = true;
    renderChrome();
    await panels[app.tab].beginEdit(load, renderChrome);
  } catch (error) {
    showError(explainErrorMessage(error.message));
    return;
  } finally {
    app.loading = false;
    renderChrome();
  }
  modeBeforeEdit = app.mode;
  app.mode = "full";
  app.editing = true;
  showError("");
  renderAll();
}

async function saveCurrent() {
  if (app.saving || app.loading || els.saveBtn.hidden || els.saveBtn.disabled) return;
  const form = forms[app.section];
  if (!form && app.tab === "plans") {
    await plans.save();
    return;
  }
  try {
    const request = form ? form.save() : panels[app.tab].save();
    if (!request) return;
    app.saving = true;
    showError("");
    renderChrome();
    const result = await request;
    if (form) {
      if (app.section === "settings") syncSchedule = true;
      showToast(result);
    } else {
      exitEditing();
      await load(app.date);
      showToast(result.message || "已保存。");
    }
  } catch (error) {
    showError(explainErrorMessage(error.message));
    showToast("保存失败，请检查输入。", true);
  } finally {
    app.saving = false;
    renderChrome();
  }
}

async function changeForecast(clear) {
  if (app.saving || app.loading) return;
  if (clear && !(await askConfirm("清除当日手动覆写并恢复天气策略？", "清除覆写"))) return;
  app.saving = true;
  renderChrome();
  showError("");
  try {
    const action = clear ? api.resetWeather : api.refreshWeather;
    const result = await action({ date: app.date });
    if (app.editing) exitEditing();
    await load(app.date);
    showToast(result.message);
  } catch (error) {
    showError(explainErrorMessage(error.message));
  } finally {
    app.saving = false;
    renderChrome();
  }
}

function hasChanges() {
  return forms[app.section]?.dirty || (app.editing && panels[app.tab].dirty);
}

async function guard(reason) {
  if (app.saving || app.loading) return false;
  if (hasChanges()) {
    if (!(await askConfirm("有未保存的修改，确定" + reason + "并放弃吗？", "放弃修改"))) {
      return false;
    }
    forms[app.section]?.reset();
  }
  if (app.editing) exitEditing();
  return true;
}

async function cancelEditing() {
  if (app.saving || app.loading) return;
  const form = forms[app.section];
  if (form) {
    form.reset();
    showError("");
    return;
  }
  if (await guard("退出编辑")) renderAll();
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
  if (!(await guard("切换日期"))) {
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
  if (!(await guard("切换页签"))) {
    return;
  }
  app.tab = tab;
  showError("");
  renderAll();
}

async function loadForm() {
  app.loading = true;
  showError("");
  renderChrome();
  try {
    await forms[app.section].read();
  } catch (error) {
    showError(explainErrorMessage(error.message));
  } finally {
    app.loading = false;
    renderChrome();
  }
}

async function switchSection(section) {
  if (!section || section === app.section || !(await guard("切换板块"))) return;
  app.section = section;
  openCalendar(false);
  showError("");
  if (forms[section]) {
    await loadForm();
  } else if (syncSchedule) {
    syncSchedule = false;
    await load(app.date);
  } else {
    renderAll();
  }
}

async function openWeatherPolicy() {
  await switchSection("settings");
  if (app.section === "settings") {
    document.getElementById("weatherPolicy").scrollIntoView({ block: "start" });
  }
}

async function refresh() {
  if (!(await guard("刷新"))) return;
  if (forms[app.section]) await loadForm();
  else await load(app.date || null);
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
  settings.bind();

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
  els.doneBtn.addEventListener("click", cancelEditing);
  els.cancelBtn.addEventListener("click", cancelEditing);

  document.addEventListener("keydown", (event) => {
    if (!els.confirmDialog.hidden) {
      if (event.key === "Escape") {
        event.preventDefault();
        settleConfirm(false);
      }
      return;
    }
    if (event.key === "Escape" && !app.saving) {
      if (!els.calendar.hidden) {
        openCalendar(false);
        return;
      }
      if (plans.closePlanForm()) {
        return;
      }
      if (app.editing) {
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
    if (hasChanges()) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
}

// The host appends the bridge SDK at the end of the document.
document.addEventListener("DOMContentLoaded", boot, { once: true });
