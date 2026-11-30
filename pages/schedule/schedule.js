/* 日程页签：默认/全量阅读态与编辑态。 */

/* 日程页签                                                            */
/* ------------------------------------------------------------------ */

function renderSchedulePanel() {
  if (app.editing) {
    els.schedulePanel.replaceChildren(renderScheduleEditor());
    return;
  }
  if (app.mode === "full") {
    els.schedulePanel.replaceChildren(renderScheduleFull());
  } else {
    els.schedulePanel.replaceChildren(renderScheduleDefault());
  }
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
    panel.append(
      dailyGrid(
        items,
        items.length === 3
          ? "daily-grid--three"
          : items.length === 2
            ? "daily-grid--two"
            : ""
      )
    );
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
  panel.append(
    dailyGrid(
      [
        ["季节", state.season],
        ["节日", state.holiday],
        ["天气概况", state.weather_summary],
      ],
      "daily-grid--three"
    )
  );
  panel.append(
    dailyGrid(
      [
        ["日程概况", state.schedule_summary],
        ["穿搭风格", state.style_summary],
      ],
      "daily-grid--two"
    )
  );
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

function validateSchedule() {
  const errors = new Map();
  if (!app.draft) {
    return { errors, error: "" };
  }
  const rows = app.draft.timeline;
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
  app.invalid = result.errors;
  app.scheduleError = result.error;
  app.dirty = Boolean(app.draft) && snapshot(app.draft) !== app.baseDraft;
  refreshScheduleErrors();
  renderChrome();
}

function refreshScheduleErrors() {
  const form = els.schedulePanel.querySelector(".schedule-editor");
  if (!form) {
    return;
  }
  form.querySelectorAll(".slot").forEach((card) => {
    const index = Number(card.dataset.index);
    const message = app.invalid.get(index) || "";
    card.classList.toggle("is-invalid", Boolean(message));
    const error = card.querySelector(".slot__error");
    if (error) {
      error.textContent = message;
      error.hidden = !message;
    }
    const label = card.querySelector(".slot__slotname");
    if (label) {
      const entry = app.draft && app.draft.timeline[index];
      label.textContent = entry ? slotNameFor(entry) || "—" : "—";
    }
  });
  const global = form.querySelector(".editor-error");
  if (global) {
    global.textContent = app.scheduleError;
    global.hidden = !app.scheduleError;
  }
}

function fieldWrap(label, control, extraClass) {
  const wrap = h("label", "field" + (extraClass ? " " + extraClass : ""));
  wrap.append(h("span", "", label), control);
  return wrap;
}

function timeInput(entry, key, index) {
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

  const startField = fieldWrap("开始时间", timeInput(entry, "start", index), "slot__time");
  const endField = fieldWrap("结束时间", timeInput(entry, "end", index), "slot__time");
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
  if (!app.draft) {
    return emptyCard("✏️", "没有可编辑的日程", "今天还没有生成生活状态快照。");
  }
  const form = document.createElement("form");
  form.className = "panel panel--pad schedule-editor";
  form.id = "scheduleForm";

  form.append(
    panelHead(null, "编辑今天的日程", [pill("编辑中", "warn")])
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
  holiday.value = app.draft.holiday;
  holiday.addEventListener("input", () => {
    app.draft.holiday = holiday.value;
    touchSchedule();
  });
  grid.append(fieldWrap("节日", holiday, "field--small"));

  const summary = document.createElement("textarea");
  summary.rows = 2;
  summary.maxLength = app.meta.limits.long_text;
  summary.value = app.draft.schedule_summary;
  summary.addEventListener("input", () => {
    app.draft.schedule_summary = summary.value;
    touchSchedule();
  });
  grid.append(fieldWrap("今日概况", summary));

  const style = document.createElement("textarea");
  style.rows = 2;
  style.maxLength = app.meta.limits.long_text;
  style.value = app.draft.style_summary;
  style.addEventListener("input", () => {
    app.draft.style_summary = style.value;
    touchSchedule();
  });
  grid.append(fieldWrap("穿搭风格", style));
  form.append(grid);

  const actions = h("div", "panel__actions editor-actions");
  actions.append(
    button("添加时段", "btn btn--ghost btn--sm", addEntry),
    button("按时间排序", "btn btn--ghost btn--sm", sortEntries)
  );
  form.append(sectionTitle("时间线", app.draft.timeline.length + " 段"), actions);

  const list = h("div", "timeline");
  app.draft.timeline.forEach((entry, index) => {
    list.append(timelineRow(entry, index, app.draft.timeline.length));
  });
  form.append(list);

  const error = h("p", "editor-error", app.scheduleError);
  error.hidden = !app.scheduleError;
  form.append(error);

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    saveSchedule();
  });
  return form;
}

function addEntry() {
  if (!app.draft) {
    return;
  }
  const last = app.draft.timeline[app.draft.timeline.length - 1];
  const bounds = intervalFor(last);
  const startMinute = bounds ? bounds[1] : 8 * 60;
  const start = Math.min(startMinute, 23 * 60);
  const end = Math.min(start + 60, 24 * 60);
  app.draft.timeline.push({
    start: minutesToClock(start),
    end: minutesToClock(end),
    schedule: "",
    outfit: last ? last.outfit : "",
    ...Object.fromEntries(
      (app.meta.optional_fields || []).map((field) => [field.key, ""])
    ),
  });
  touchSchedule();
  renderSection();
}

function removeEntry(index) {
  if (!app.draft) {
    return;
  }
  app.draft.timeline.splice(index, 1);
  touchSchedule();
  renderSection();
}

function moveEntry(index, delta) {
  if (!app.draft) {
    return;
  }
  const target = index + delta;
  if (target < 0 || target >= app.draft.timeline.length) {
    return;
  }
  const [entry] = app.draft.timeline.splice(index, 1);
  app.draft.timeline.splice(target, 0, entry);
  touchSchedule();
  renderSection();
}

function sortEntries() {
  if (!app.draft) {
    return;
  }
  app.draft.timeline.sort((left, right) => {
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
  touchSchedule();
  renderSection();
}

async function saveSchedule() {
  if (app.saving || !app.payload) {
    return;
  }
  if (!app.payload.editable) {
    showToast("当前日程不可编辑。", true);
    return;
  }
  const result = validateSchedule();
  app.invalid = result.errors;
  app.scheduleError = result.error;
  if (result.errors.size || result.error) {
    refreshScheduleErrors();
    renderChrome();
    showToast(
      result.error || result.errors.values().next().value,
      true
    );
    return;
  }
  const timeline = app.draft.timeline.map((entry) => {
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
  app.saving = true;
  showError("");
  renderChrome();
  try {
    const message = await bridge.apiPost("schedule/save", {
      date: app.date,
      holiday: app.draft.holiday,
      schedule_summary: app.draft.schedule_summary,
      style_summary: app.draft.style_summary,
      timeline,
    });
    app.saving = false;
    exitEditing();
    await load(app.date);
    showToast((message && message.message) || "日程已保存。");
  } catch (error) {
    app.saving = false;
    showError(explainErrorMessage(error && error.message));
    showToast("保存失败，请检查输入。", true);
    renderChrome();
  }
}
