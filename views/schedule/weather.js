import { api } from "./api.js";
import { app, dayPrefix, fieldVisible, text, weatherIcon } from "./state.js";
import {
  button, els, h, infoBox, panelHead, pill, showToast, updateEditActions,
} from "./ui.js";

const SOURCE_LABELS = {
  none: "不使用天气",
  override: "手动覆写",
  generated: "模拟天气",
  state: "当日快照",
  forecast: "真实天气",
};

let weatherDraft = [];
let baseWeather = "";
let weatherInvalid = new Set();
export let dirty = false;

export function beginEdit() {
  const payload = app.payload;
  weatherDraft = weatherDraftFrom(payload.weather_manual_draft || payload.weather);
  baseWeather = weatherSignature(weatherDraft);
  weatherInvalid = validateWeather();
}

export function discard() {
  weatherDraft = [];
  baseWeather = "";
  weatherInvalid.clear();
  dirty = false;
}

export function renderActions() {
  const canSave = dirty || app.payload.weather_source === "none";
  updateEditActions(dirty, canSave && !weatherInvalid.size);
}

export function render(openPolicy, changeForecast) {
  const panel = h("section", "panel panel--pad");
  const payload = app.payload;
  if (!payload) return panel;
  const { weather_source: source, weather_place: place, weather_forecast: policy } = payload;
  const canEdit = payload.weather_editable && (payload.is_today || payload.is_tomorrow);
  const actions = [];
  const clear = () => button("清除覆写", "btn btn--danger btn--sm", () => changeForecast(true));
  if (app.editing) {
    if (canEdit && payload.weather_override) actions.push(clear());
  } else {
    if (app.mode === "full") {
      const location = source === "forecast" && place ? "（" + place + "）" : "";
      actions.push(pill("来源 · " + SOURCE_LABELS[source] + location, "muted"));
    }
    if (payload.season && fieldVisible("season")) {
      actions.push(h("span", "season-badge", payload.season));
    }
    actions.push(button("天气策略", "btn btn--ghost btn--sm", openPolicy));
  }
  panel.append(panelHead(null, dayPrefix() + " · 天气", actions));
  if (!fieldVisible("weather")) {
    panel.append(infoBox("当前配置对 Bot 隐藏"));
    return panel;
  }
  if (app.editing) {
    const editor = h("div", "weather-editor");
    const note = h("p", "weather-error");
    note.hidden = true;
    editor.append(weatherTable(weatherDraft, true), note);
    panel.append(editor);
    return panel;
  }
  const summary = h("div", "weather-summary");
  let description = payload.weather_summary || "暂无天气概览。";
  if (source === "none") {
    if (payload.is_history) description = "当日无天气记录。";
    else if (policy.mode === "disabled") description = "已关闭天气。";
    else if (payload.is_tomorrow) description = "暂无明日预报。";
    else description = "未能获取「" + policy.place + "」的真实天气。";
  }
  summary.append(h("p", "weather-summary__text", description));
  if (canEdit && payload.weather_override) {
    summary.append(clear());
  } else if (canEdit && policy.mode === "forecast") {
    const refresh = button("刷新预报", "btn btn--ghost btn--sm", async () => {
      refresh.disabled = true;
      refresh.textContent = "刷新中…";
      try {
        await changeForecast(false);
      } finally {
        refresh.textContent = "刷新预报";
        refresh.disabled = false;
      }
    });
    summary.append(refresh);
  }
  panel.append(summary);
  if (payload.weather.length) panel.append(weatherTable(payload.weather, false));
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
  const forecastMap = new Map(app.meta.forecast_slots.map((slot) => [slot.name, slot]));
  rows.forEach((row, index) => {
    const tr = document.createElement("tr");
    tr.dataset.index = String(index);
    const slot = slotMap.get(row.time);
    const timeCell = h("td", "weather-table__time");
    const forecast = forecastMap.get(row.time);
    timeCell.append(h("span", "", forecast ? forecast.start + " — " + forecast.end : row.time));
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
      tr.append(h("td", "", row.precipitation || app.meta.weather_default.precipitation));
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
    temperature.min = app.meta.limits.temperature_min;
    temperature.max = app.meta.limits.temperature_max;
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
    wind.maxLength = app.meta.limits.wind;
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
    const row = map.get(slot.name) || app.meta.weather_default;
    const temp = Number(row.temperature);
    const probability = Number(row.precipitation_probability);
    return {
      time: slot.name,
      condition: row.condition,
      temperature: temp,
      precipitation: row.precipitation,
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
  weatherDraft.forEach((row, index) => {
    const rawTemperature = text(row.temperature).trim();
    const rawProbability = text(row.precipitation_probability).trim();
    const temperature = Number(rawTemperature);
    const probability = Number(rawProbability);
    if (
      !rawTemperature ||
      !Number.isInteger(temperature) ||
      temperature < app.meta.limits.temperature_min ||
      temperature > app.meta.limits.temperature_max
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
  dirty = weatherSignature(weatherDraft) !== baseWeather;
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
  return api.saveWeather({
    date: app.date,
    weather: weatherDraft.map((row) => ({
      ...row,
      temperature: Number(row.temperature),
      precipitation_probability: Number(row.precipitation_probability),
      wind: row.wind.trim(),
    })),
  });
}
