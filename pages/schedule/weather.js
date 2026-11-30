/* 天气页签：8 时段阅读、编辑、保存与恢复自动。 */

/* ------------------------------------------------------------------ */
/* 天气页签                                                            */
/* ------------------------------------------------------------------ */

function renderWeatherPanel() {
  const panel = h("section", "panel panel--pad");
  const fields = visibleFields();
  const visible = app.mode === "full" || fields.has("weather");
  panel.append(
    panelHead(
      null,
      dayPrefix() + " · 天气",
      [
        app.mode === "full" ? pill("来源 · " + sourceLabel(), "muted") : null,
        app.payload && app.payload.season
          ? h("span", "season-badge", app.payload.season)
          : null,
      ]
    )
  );

  if (!visible) {
    panel.append(infoBox("当前配置对 Bot 隐藏"));
    return panel;
  }

  if (app.editing) {
    panel.append(renderWeatherEditor());
    return panel;
  }

  const summary = text(app.payload && app.payload.weather_summary);
  const summaryCard = h("div", "weather-summary");
  summaryCard.append(h("p", "weather-summary__text", summary || "暂无天气概览。"));
  const meta = h("div", "weather-meta");
  if (app.payload && app.payload.is_tomorrow) {
    meta.append(pill("明天尚未生成 · 可预设", "warn"));
  }
  if (app.mode === "full" && app.payload && app.payload.weather_override) {
    meta.append(pill("手动覆写", "warn"));
  }
  if (meta.childElementCount) {
    summaryCard.append(meta);
  }
  panel.append(summaryCard);

  const rows = Array.isArray(app.payload && app.payload.weather)
    ? app.payload.weather
    : [];
  if (!rows.length) {
    panel.append(infoBox("暂无天气数据。"));
    return panel;
  }
  panel.append(weatherTable(rows, false));
  return panel;
}

function weatherTable(rows, editable) {
  const wrap = h("div", "weather-table-wrap");
  const table = h("table", "weather-table");
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  const columns = ["时段", "天气", "气温", "降水", "概率", "风力"];
  for (const column of columns) {
    headRow.append(h("th", "", column));
  }
  thead.append(headRow);
  table.append(thead);

  const body = document.createElement("tbody");
  const slotMap = new Map(
    (app.meta.natural_slots || []).map((slot) => [slot.name, slot])
  );
  rows.forEach((row, index) => {
    const tr = document.createElement("tr");
    tr.dataset.index = String(index);
    const slot = slotMap.get(row.time);
    const timeCell = h("td", "weather-table__time");
    timeCell.append(h("span", "", row.time));
    if (slot) {
      timeCell.append(h("span", "meta", " " + slot.start + "—" + slot.end));
    }
    tr.append(timeCell);

    if (!editable) {
      tr.append(
        h(
          "td",
          "",
          (row.icon || weatherIcon(row.condition)) + " " + (row.condition || "未知")
        )
      );
      tr.append(h("td", "", row.temperature != null ? row.temperature + "℃" : "—"));
      tr.append(h("td", "", row.precipitation || "无"));
      tr.append(
        h(
          "td",
          "",
          row.precipitation_probability != null
            ? row.precipitation_probability + "%"
            : "—"
        )
      );
      tr.append(h("td", "", row.wind || "—"));
      body.append(tr);
      return;
    }

    const draft = app.weatherDraft[index];
    const condition = document.createElement("select");
    for (const option of app.meta.weather_conditions) {
      const node = document.createElement("option");
      node.value = option;
      node.textContent = weatherIcon(option) + " " + option;
      condition.append(node);
    }
    condition.value = draft.condition;
    condition.addEventListener("change", () => {
      draft.condition = condition.value;
      touchWeather();
    });

    const temperature = document.createElement("input");
    temperature.type = "number";
    temperature.min = "-50";
    temperature.max = "60";
    temperature.value = text(draft.temperature);
    temperature.addEventListener("input", () => {
      draft.temperature = temperature.value;
      touchWeather();
    });

    const precipitation = document.createElement("select");
    for (const option of app.meta.precipitation_options) {
      const node = document.createElement("option");
      node.value = option;
      node.textContent = option;
      precipitation.append(node);
    }
    if (!app.meta.precipitation_options.includes(draft.precipitation)) {
      precipitation.append(h("option", "", draft.precipitation));
    }
    precipitation.value = draft.precipitation;
    precipitation.addEventListener("change", () => {
      draft.precipitation = precipitation.value;
      touchWeather();
    });

    const probability = document.createElement("input");
    probability.type = "number";
    probability.min = "0";
    probability.max = "100";
    probability.value = text(draft.precipitation_probability);
    probability.addEventListener("input", () => {
      draft.precipitation_probability = probability.value;
      touchWeather();
    });

    const wind = document.createElement("input");
    wind.type = "text";
    wind.maxLength = 40;
    wind.value = draft.wind;
    wind.addEventListener("input", () => {
      draft.wind = wind.value;
      touchWeather();
    });

    tr.append(
      cellWrap(condition),
      cellWrap(temperature),
      cellWrap(precipitation),
      cellWrap(probability),
      cellWrap(wind)
    );
    body.append(tr);
  });
  table.append(body);
  wrap.append(table);
  return wrap;
}

function cellWrap(control) {
  const cell = document.createElement("td");
  cell.append(control);
  return cell;
}

function validateWeather() {
  const invalid = new Set();
  app.weatherDraft.forEach((row, index) => {
    const rawTemperature = text(row.temperature).trim();
    const rawProbability = text(row.precipitation_probability).trim();
    const temperature = Number(rawTemperature);
    const probability = Number(rawProbability);
    if (
      !rawTemperature ||
      !Number.isInteger(temperature) ||
      temperature < -50 ||
      temperature > 60
    ) {
      invalid.add(index);
    }
    if (
      !rawProbability ||
      !Number.isInteger(probability) ||
      probability < 0 ||
      probability > 100
    ) {
      invalid.add(index);
    }
    if (!text(row.condition).trim()) {
      invalid.add(index);
    }
  });
  return invalid;
}

function touchWeather() {
  app.weatherInvalid = validateWeather();
  app.dirty = weatherSignature(app.weatherDraft) !== app.baseWeather;
  refreshWeatherErrors();
  renderChrome();
}

function refreshWeatherErrors() {
  const wrap = els.weatherPanel.querySelector(".weather-table");
  if (!wrap) {
    return;
  }
  wrap.querySelectorAll("tbody tr").forEach((row) => {
    const index = Number(row.dataset.index);
    row.classList.toggle("is-invalid", app.weatherInvalid.has(index));
  });
  const note = els.weatherPanel.querySelector(".weather-error");
  if (note) {
    const names = [...app.weatherInvalid]
      .map((index) => {
        const row = app.weatherDraft[index];
        return row ? row.time : "第 " + (index + 1) + " 时段";
      })
      .join("、");
    note.textContent = names ? "请检查这些时段的气温、概率或天气：" + names : "";
    note.hidden = !names;
  }
}

function renderWeatherEditor() {
  const wrap = h("div", "weather-editor");
  wrap.append(
    h(
      "p",
      "hint",
      "8 个自然时段；气温 -50～60 ℃，降水概率 0～100%。"
    )
  );
  wrap.append(weatherTable(app.weatherDraft, true));
  const note = h("p", "weather-error", "");
  note.hidden = true;
  wrap.append(note);
  if (app.weatherInvalid.size) {
    const names = [...app.weatherInvalid]
      .map((index) => app.weatherDraft[index] && app.weatherDraft[index].time)
      .filter(Boolean)
      .join("、");
    note.textContent = "请检查这些时段的气温、概率或天气：" + names;
    note.hidden = false;
  }
  return wrap;
}

async function saveWeather() {
  if (app.saving || !app.payload) {
    return;
  }
  if (!app.payload.weather_editable) {
    showToast("当前天气不可编辑。", true);
    return;
  }
  app.weatherInvalid = validateWeather();
  if (app.weatherInvalid.size) {
    refreshWeatherErrors();
    renderChrome();
    showToast("存在无效的天气输入，请检查气温与降水概率。", true);
    return;
  }
  const rows = app.weatherDraft.map((row) => ({
    time: row.time,
    condition: row.condition,
    temperature: Number(row.temperature),
    precipitation: row.precipitation,
    precipitation_probability: Number(row.precipitation_probability),
    wind: text(row.wind).trim(),
  }));
  app.saving = true;
  showError("");
  renderChrome();
  try {
    const result = await bridge.apiPost("schedule/weather/save", {
      date: app.date,
      weather: rows,
    });
    app.saving = false;
    exitEditing();
    await load(app.date);
    showToast((result && result.message) || "天气已保存。");
  } catch (error) {
    app.saving = false;
    showError(explainErrorMessage(error && error.message));
    showToast("天气保存失败。", true);
    renderChrome();
  }
}

async function resetWeather() {
  if (app.saving || !app.editing || app.tab !== "weather") {
    return;
  }
  if (
    !(await askConfirm("恢复为自动生成的天气？手动覆写将被清除。", "恢复自动"))
  ) {
    return;
  }
  app.saving = true;
  showError("");
  renderChrome();
  try {
    const result = await bridge.apiPost("schedule/weather/reset", {
      date: app.date,
    });
    app.payload = result;
    app.weatherDraft = weatherDraftFrom(result.weather);
    app.baseWeather = weatherSignature(app.weatherDraft);
    app.weatherInvalid = new Set();
    app.dirty = false;
    try {
      app.botView = await bridge.apiGet("schedule/bot_view", {
        date: app.date,
      });
    } catch (error) {
      app.botView = { ...(app.botView || {}), ...(result.bot_view || {}) };
    }
    showToast((result && result.message) || "已恢复自动生成。");
  } catch (error) {
    showError(explainErrorMessage(error && error.message));
    showToast("恢复自动失败。", true);
  } finally {
    app.saving = false;
    renderAll();
  }
}
