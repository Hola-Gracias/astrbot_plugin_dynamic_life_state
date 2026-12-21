import { api } from "./api.js";
import { app, dayPrefix, fieldVisible, text, weatherIcon } from "./state.js";
import {
  els, h, infoBox, panelHead, pill, showToast, updateEditActions,
} from "./ui.js";

/* 天气页签：8 时段阅读、编辑、保存与恢复自动。 */

const SOURCE_LABELS = {
  none: "无",
  override: "手动覆写",
  generated: "自动生成",
  state: "当日快照",
  forecast: "真实天气",
};

let weatherDraft = [];
let forecastDraft = null;
let baseWeather = "";
let weatherInvalid = new Set();
export let dirty = false;

export function beginEdit() {
  const payload = app.payload;
  forecastDraft = { enabled: false, place: "", ...payload.weather_forecast };
  weatherDraft = weatherDraftFrom(payload.weather_manual_draft || payload.weather);
  baseWeather = weatherSignature(weatherDraft);
  weatherInvalid = validateWeather();
}

export function discard() {
  weatherDraft = [];
  forecastDraft = null;
  baseWeather = "";
  weatherInvalid.clear();
  dirty = false;
}

export function renderActions() {
  const missingPlace = forecastDraft.enabled && !forecastDraft.place.trim();
  updateEditActions(dirty, dirty && !weatherInvalid.size && !missingPlace);
}

export function render() {
  const panel = h("section", "panel panel--pad");
  const visible = fieldVisible("weather");
  const headActions = [];
  if (app.editing) {
    headActions.push(weatherForecastToggle());
    if (forecastDraft.enabled) {
      headActions.push(weatherPlaceField());
    }
  } else {
    if (app.mode === "full") {
      headActions.push(pill("来源 · " + sourceLabel(), "muted"));
    }
    if (app.payload && app.payload.season) {
      headActions.push(h("span", "season-badge", app.payload.season));
    }
  }
  panel.append(
    panelHead(
      null,
      dayPrefix() + " · 天气",
      headActions,
      app.editing ? [els.dirtyPill] : []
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

function sourceLabel() {
  return SOURCE_LABELS[text(app.payload && app.payload.weather_source)] || "无";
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

    const draft = weatherDraft[index];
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

function validateWeather() {
  const invalid = new Set();
  if (forecastDraft.enabled) {
    return invalid;
  }
  weatherDraft.forEach((row, index) => {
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
  weatherInvalid = validateWeather();
  const saved = app.payload.weather_forecast;
  dirty = forecastDraft.enabled !== saved.enabled ||
    forecastDraft.place.trim() !== saved.place ||
    (!forecastDraft.enabled && weatherSignature(weatherDraft) !== baseWeather);
  refreshWeatherErrors();
  renderActions();
}

function refreshWeatherErrors() {
  const wrap = els.weatherPanel.querySelector(".weather-table");
  if (!wrap) {
    return;
  }
  wrap.querySelectorAll("tbody tr").forEach((row) => {
    const index = Number(row.dataset.index);
    row.classList.toggle("is-invalid", weatherInvalid.has(index));
  });
  const note = els.weatherPanel.querySelector(".weather-error");
  if (note) {
    const names = [...weatherInvalid]
      .map((index) => {
        const row = weatherDraft[index];
        return row ? row.time : "第 " + (index + 1) + " 时段";
      })
      .join("、");
    note.textContent = names ? "请检查这些时段的气温、概率或天气：" + names : "";
    note.hidden = !names;
  }
}

function weatherForecastToggle() {
  const input = document.createElement("input");
  input.type = "checkbox";
  input.setAttribute("role", "switch");
  input.checked = forecastDraft.enabled;
  input.addEventListener("change", () => {
    forecastDraft.enabled = input.checked;
    touchWeather();
    els.weatherPanel.replaceChildren(render());
  });
  const track = h("span", "switch__track");
  const control = h("span", "switch");
  control.append(input, track);
  const toggle = h("label", "weather-forecast-toggle");
  toggle.append(control, h("span", "weather-forecast-toggle__label", "真实天气"));
  return toggle;
}

function weatherPlaceField() {
  const field = h("label", "weather-place");
  const place = document.createElement("input");
  place.type = "text";
  place.maxLength = 80;
  place.placeholder = "例如：上海";
  place.value = forecastDraft.place;
  place.addEventListener("input", () => {
    forecastDraft.place = place.value;
    touchWeather();
  });
  field.append(h("span", "weather-place__label", "地点"), place);
  return field;
}

function renderWeatherEditor() {
  const wrap = h("div", "weather-editor");
  if (forecastDraft.enabled) {
    wrap.append(h("p", "hint", "支持中国大陆地点。当天没有预报或地点变更时，保存后获取预报。手动预设优先。"));
    if (app.payload.weather_source === "forecast") {
      wrap.append(weatherTable(app.payload.weather, false));
    }
    return wrap;
  }
  wrap.append(
    h(
      "p",
      "hint",
      "8 个自然时段；气温 -50～60 ℃，降水概率 0～100%。"
    )
  );
  wrap.append(weatherTable(weatherDraft, true));
  const note = h("p", "weather-error", "");
  note.hidden = true;
  wrap.append(note);
  if (weatherInvalid.size) {
    const names = [...weatherInvalid]
      .map((index) => weatherDraft[index] && weatherDraft[index].time)
      .filter(Boolean)
      .join("、");
    note.textContent = "请检查这些时段的气温、概率或天气：" + names;
    note.hidden = false;
  }
  return wrap;
}

export function save() {
  if (!app.payload.weather_editable) {
    showToast("当前天气不可编辑。", true);
    return;
  }
  weatherInvalid = validateWeather();
  if (weatherInvalid.size) {
    refreshWeatherErrors();
    renderActions();
    showToast("存在无效的天气输入，请检查气温与降水概率。", true);
    return;
  }
  const data = { date: app.date, forecast: forecastDraft };
  if (!forecastDraft.enabled && weatherSignature(weatherDraft) !== baseWeather) {
    data.weather = weatherDraft.map((row) => ({
      time: row.time,
      condition: row.condition,
      temperature: Number(row.temperature),
      precipitation: row.precipitation,
      precipitation_probability: Number(row.precipitation_probability),
      wind: text(row.wind).trim(),
    }));
  }
  return api.saveWeather(data);
}
