/* 页面外壳：顶栏/控制栏/迷你日历、主渲染调度、编辑态与导航、生成定制、启动。 */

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

function invalidCount() {
  if (app.tab === "schedule") {
    return app.invalid.size + (app.scheduleError ? 1 : 0);
  }
  if (app.tab === "weather") {
    return app.weatherInvalid.size;
  }
  return 0;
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
  els.resetAutoBtn.hidden = !editable || app.tab !== "weather";
  els.editBtn.disabled = !capability.allowed || app.loading;
  els.editBtn.title = capability.reason || "编辑当前页签";

  const blocked = app.saving || (app.tab !== "plans" && (!app.dirty || invalidCount() > 0));
  els.saveBtn.disabled = blocked;
  els.saveBtn.textContent = app.saving ? "保存中…" : "保存";
  els.cancelBtn.disabled = app.saving;
  els.resetAutoBtn.disabled = app.saving;

  els.dirtyPill.hidden = !editable || !app.dirty;

  renderStatus();
}

function renderStatus() {
  els.statusLine.hidden = !app.dirty;
}

/* ------------------------------------------------------------------ */
/* 迷你日历                                                            */
/* ------------------------------------------------------------------ */

function calendarCells(month) {
  const parts = text(month).split("-").map(Number);
  if (parts.length !== 2 || parts.some((item) => Number.isNaN(item))) {
    return [];
  }
  const year = parts[0];
  const monthIndex = parts[1];
  const first = Date.UTC(year, monthIndex - 1, 1);
  const offset = (new Date(first).getUTCDay() + 6) % 7;
  const total = new Date(Date.UTC(year, monthIndex, 0)).getUTCDate();
  const cells = [];
  for (let i = 0; i < offset; i += 1) {
    cells.push(null);
  }
  for (let day = 1; day <= total; day += 1) {
    const stamp = Date.UTC(year, monthIndex - 1, day);
    const value = new Date(stamp);
    cells.push(
      value.getUTCFullYear() +
        "-" +
        pad2(value.getUTCMonth() + 1) +
        "-" +
        pad2(value.getUTCDate())
    );
  }
  while (cells.length % 7 !== 0) {
    cells.push(null);
  }
  return cells;
}

function renderCalendar() {
  if (els.calendar.hidden) {
    return;
  }
  const parts = text(app.calendarMonth).split("-").map(Number);
  if (parts.length !== 2 || parts.some((item) => Number.isNaN(item))) {
    return;
  }
  els.calTitle.textContent = parts[0] + " 年 " + parts[1] + " 月";
  els.calGrid.replaceChildren();
  for (const iso of calendarCells(app.calendarMonth)) {
    if (!iso) {
      els.calGrid.append(h("span", "cal__blank"));
      continue;
    }
    const node = h("button", "cal__day", String(Number(iso.slice(8))));
    node.type = "button";
    node.dataset.date = iso;
    node.classList.toggle("is-today", iso === app.today);
    node.classList.toggle("is-selected", iso === app.date);
    node.classList.toggle("has-schedule", app.available.has(iso));
    const future = Boolean(app.tomorrow) && iso > app.tomorrow;
    node.classList.toggle("is-disabled", future);
    node.classList.toggle(
      "is-muted",
      iso !== app.today && !app.available.has(iso)
    );
    node.disabled = future;
    let label = iso + " " + weekdayOf(iso);
    if (app.available.has(iso)) {
      label += "，有日程";
    } else if (iso < app.today) {
      label += "，无日程记录";
    }
    node.setAttribute("aria-label", label);
    if (iso === app.date) {
      node.setAttribute("aria-current", "date");
    }
    node.addEventListener("click", () => requestDate(iso));
    els.calGrid.append(node);
  }
}

function openCalendar(open) {
  const shouldOpen = open == null ? els.calendar.hidden : Boolean(open);
  if (shouldOpen && !app.date) {
    return;
  }
  els.calendar.hidden = !shouldOpen;
  els.dateBtn.setAttribute("aria-expanded", String(shouldOpen));
  app.calendarOpen = shouldOpen;
  if (shouldOpen) {
    app.calendarMonth = app.date.slice(0, 7);
    renderCalendar();
  }
}

function shiftCalendarMonth(delta) {
  const parts = text(app.calendarMonth).split("-").map(Number);
  if (parts.length !== 2) {
    return;
  }
  const value = new Date(Date.UTC(parts[0], parts[1] - 1 + delta, 1));
  app.calendarMonth =
    value.getUTCFullYear() + "-" + pad2(value.getUTCMonth() + 1);
  renderCalendar();
}


/* ------------------------------------------------------------------ */
/* 主渲染                                                              */
/* ------------------------------------------------------------------ */

function renderAll() {
  renderChrome();
  renderSection();
  if (app.calendarOpen) {
    renderCalendar();
  }
}

function renderSection() {
  if (app.section === "custom") {
    renderCustomState();
    return;
  }
  const panels = {
    schedule: els.schedulePanel,
    plans: els.plansPanel,
    weather: els.weatherPanel,
  };
  for (const [key, node] of Object.entries(panels)) {
    node.hidden = key !== app.tab;
  }
  els.loadingState.hidden = !app.loading;
  if (app.loading) {
    panels[app.tab].replaceChildren();
    return;
  }
  if (app.tab === "schedule") {
    renderSchedulePanel();
  } else if (app.tab === "plans") {
    els.plansPanel.replaceChildren(renderPlansPanel());
  } else {
    els.weatherPanel.replaceChildren(renderWeatherPanel());
  }
}


/* ------------------------------------------------------------------ */
/* 编辑态与导航守卫                                                    */
/* ------------------------------------------------------------------ */

function exitEditing() {
  app.editing = false;
  app.dirty = false;
  app.invalid = new Map();
  app.scheduleError = "";
  app.weatherInvalid = new Set();
  app.planForm = null;
  app.planFormDirty = false;
  app.planError = "";
  app.mode = app.modeBeforeEdit;
  resetDrafts();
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
  if (app.tab === "plans") {
    if (!(await enterPlansEditing())) {
      return;
    }
  }
  app.modeBeforeEdit = app.mode;
  app.mode = "full";
  app.editing = true;
  app.dirty = false;
  app.invalid = new Map();
  app.scheduleError = "";
  app.weatherInvalid = new Set();
  app.planForm = null;
  app.planFormDirty = false;
  app.planError = "";
  if (app.tab === "schedule" && app.payload && app.payload.state) {
    app.draft = normalizeDraft(app.payload.state);
    app.baseDraft = snapshot(app.draft);
  }
  if (app.tab === "weather") {
    app.weatherDraft = weatherDraftFrom(app.payload && app.payload.weather);
    app.baseWeather = weatherSignature(app.weatherDraft);
    app.weatherInvalid = validateWeather();
  }
  showError("");
  renderAll();
}

async function guardEditing(reason) {
  if (!app.editing) {
    return true;
  }
  if (
    app.dirty &&
    !(await askConfirm("有未保存的修改，确定" + reason + "并放弃吗？", "放弃修改"))
  ) {
    return false;
  }
  exitEditing();
  return true;
}

async function guardCustom() {
  if (!app.customDirty) {
    return true;
  }
  if (!(await askConfirm("有未保存的定制修改，确定放弃吗？", "放弃修改"))) {
    return false;
  }
  restoreCustomInputs();
  return true;
}

async function cancelEditing() {
  if (app.saving) {
    return;
  }
  if (app.dirty && !(await askConfirm("放弃未保存的修改？", "放弃修改"))) {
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
  app.planForm = null;
  app.planError = "";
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
  } else if (!(await guardCustom())) {
    return;
  }
  app.section = section;
  openCalendar(false);
  showError("");
  if (section === "custom" && !app.customLoaded) {
    try {
      await readCustom();
    } catch (error) {
      showError(explainErrorMessage(error && error.message));
    }
  }
  renderAll();
}

async function refresh() {
  if (!bridge || app.saving || app.loading) {
    return;
  }
  if (app.section === "custom") {
    if (!(await guardCustom())) {
      return;
    }
    try {
      await readCustom();
      showError("");
      renderAll();
      showToast("已刷新生成定制。");
    } catch (error) {
      showError(explainErrorMessage(error && error.message));
    }
    return;
  }
  if (!(await guardEditing("刷新"))) {
    return;
  }
  await load(app.date || null);
}

/* ------------------------------------------------------------------ */
/* 生成定制                                                            */
/* ------------------------------------------------------------------ */

function customValues() {
  return {
    routine_skeleton: els.routineInput.value,
    style_preferences: els.stylePreferencesInput.value,
  };
}

function renderCustomState() {
  const limit = (app.meta && app.meta.limits.customization) || 2000;
  fitCustomTextareas();
  els.routineCount.textContent = [...els.routineInput.value].length + " / " + limit;
  els.styleCount.textContent =
    [...els.stylePreferencesInput.value].length + " / " + limit;

  if (!app.customLoaded) {
    setPill(els.customSavedPill, app.loading ? "读取中…" : "未读取", "muted");
  } else if (app.customDirty) {
    setPill(els.customSavedPill, "有未保存修改", "warn");
  } else {
    setPill(els.customSavedPill, "已保存", "ok");
  }
  els.saveCustomBtn.disabled = !app.customDirty || app.saving;
  els.resetCustomBtn.disabled = !app.customDirty || app.saving;
}

function markCustomDirty() {
  if (!app.customLoaded) {
    return;
  }
  app.customDirty = snapshot(customValues()) !== app.customBase;
  renderCustomState();
}

async function saveCustom() {
  if (app.saving || !app.customDirty) {
    return;
  }
  app.saving = true;
  showError("");
  renderCustomState();
  try {
    const result = await bridge.apiPost("customization/save", customValues());
    app.custom = {
      routine_skeleton: text(result.routine_skeleton),
      style_preferences: text(result.style_preferences),
    };
    app.customBase = snapshot(app.custom);
    app.customDirty = false;
    showToast("生成定制已保存。");
  } catch (error) {
    showError(explainErrorMessage(error && error.message));
    showToast("保存生成定制失败。", true);
  } finally {
    app.saving = false;
    renderCustomState();
    renderChrome();
  }
}

function resetCustom() {
  restoreCustomInputs();
  showToast("已还原为上次保存的内容。");
}

/* ------------------------------------------------------------------ */
/* 事件绑定与启动                                                      */
/* ------------------------------------------------------------------ */

function bindEvents() {
  els.sideNav.querySelectorAll("[data-section]").forEach((node) => {
    node.addEventListener("click", () => switchSection(node.dataset.section));
  });
  els.refreshBtn.addEventListener("click", refresh);
  els.prevBtn.addEventListener("click", () => requestDate(shiftDate(app.date, -1)));
  els.nextBtn.addEventListener("click", () => {
    if (!app.tomorrow || app.date >= app.tomorrow) {
      return;
    }
    requestDate(shiftDate(app.date, 1));
  });
  els.todayBtn.addEventListener("click", () => {
    if (app.today) {
      requestDate(app.today);
    }
  });
  els.dateBtn.addEventListener("click", () => openCalendar());
  els.calendar.addEventListener("click", (event) => {
    const control = event.target.closest("[data-cal]");
    if (!control) {
      return;
    }
    event.stopPropagation();
    shiftCalendarMonth(control.dataset.cal === "prev" ? -1 : 1);
  });
  els.modeSwitch.querySelectorAll("[data-mode]").forEach((node) => {
    node.addEventListener("click", () => switchMode(node.dataset.mode));
  });
  els.tabSwitch.querySelectorAll("[data-tab]").forEach((node) => {
    node.addEventListener("click", () => switchTab(node.dataset.tab));
  });
  els.editBtn.addEventListener("click", enterEditing);
  els.saveBtn.addEventListener("click", () => {
    if (!app.editing || app.saving) {
      return;
    }
    if (app.tab === "plans") {
      finishPlansEditing();
    } else if (app.tab === "weather") {
      saveWeather();
    } else {
      saveSchedule();
    }
  });
  els.cancelBtn.addEventListener("click", cancelEditing);
  els.resetAutoBtn.addEventListener("click", resetWeather);

  els.customForm.addEventListener("input", markCustomDirty);
  els.customForm.addEventListener("submit", (event) => {
    event.preventDefault();
    saveCustom();
  });
  els.resetCustomBtn.addEventListener("click", resetCustom);

  els.confirmOk.addEventListener("click", () => settleConfirm(true));
  els.confirmCancel.addEventListener("click", () => settleConfirm(false));
  els.confirmDialog
    .querySelector("[data-modal='backdrop']")
    .addEventListener("click", () => settleConfirm(false));

  document.addEventListener("click", (event) => {
    if (
      !els.calendar.hidden &&
      !els.calendar.contains(event.target) &&
      !els.dateBtn.contains(event.target)
    ) {
      openCalendar(false);
    }
  });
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
      if (app.planForm) {
        closePlanForm();
        return;
      }
      if (app.editing && app.tab === "schedule") {
        cancelEditing();
        return;
      }
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      if (app.section === "custom") {
        saveCustom();
      } else if (app.editing) {
        if (app.tab === "plans") {
          finishPlansEditing();
        } else if (app.tab === "weather") {
          saveWeather();
        } else {
          saveSchedule();
        }
      }
    }
  });
  window.addEventListener("beforeunload", (event) => {
    if ((app.editing && app.dirty) || app.customDirty) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  window.addEventListener("resize", () => openCalendar(false));
}

async function boot() {
  bindEvents();
  resolveBridge();
  if (!bridge) {
    showError(
      "无法连接到 AstrBot WebUI 桥接，请从插件详情页或左侧导航打开本页面。"
    );
    app.loading = false;
    renderAll();
    return;
  }
  try {
    const context = await bridge.ready();
    applyContext(context);
    if (typeof bridge.onContext === "function") {
      bridge.onContext(applyContext);
    }
    app.meta = await bridge.apiGet("schedule/meta");
    els.routineInput.maxLength = app.meta.limits.customization;
    els.stylePreferencesInput.maxLength = app.meta.limits.customization;
    renderAll();
    await load(null);
  } catch (error) {
    app.loading = false;
    showError(explainErrorMessage(error && error.message));
    renderAll();
  }
}

// Wait for DOMContentLoaded: the host appends its bridge SDK before </body>,
// i.e. after this script has been parsed and executed.
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot, { once: true });
} else {
  boot();
}
