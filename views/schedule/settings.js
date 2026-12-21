import { api } from "./api.js";
import { app } from "./state.js";
import { button, els, h, updateFormActions } from "./ui.js";

const form = els.settingsForm;
const input = form.querySelector("#sessionInput");
const list = form.querySelector("#sessionList");
const reference = form.querySelector("#referenceDays");
const retention = form.querySelector("#retentionDays");
const permanent = form.querySelector("#permanent");
const place = form.querySelector("#weatherPlace");
const fields = form.querySelector("#contentFields");
let saved = null;
let draft;
export let dirty = false;

function segmented(id, options, change) {
  const group = form.querySelector(id);
  for (const { value, label } of options) {
    const node = button(label, "segmented__item", () => {
      change(value);
      render();
    });
    node.value = value;
    group.append(node);
  }
}

function select(id, value) {
  for (const node of form.querySelectorAll(id + " button")) {
    const active = node.value === value;
    node.classList.toggle("is-active", active);
    node.setAttribute("aria-pressed", String(active));
  }
}

export function bind() {
  const options = app.meta.config_options;
  reference.max = app.meta.limits.history_reference_days;
  place.maxLength = app.meta.limits.weather_place;
  segmented("#sessionModes", options.session_list_modes, (v) => draft.session_list_mode = v);
  segmented("#injectionModes", options.injection_modes, (v) => draft.injection_mode = v);
  segmented("#weatherModes", options.weather_modes, (v) => draft.weather_forecast.mode = v);
  segmented("#fallbackPolicies", options.weather_fallback_policies, (v) => draft.weather_forecast.fallback_policy = v);

  for (const { value, label } of options.injection_time_scopes) {
    const item = h("label", "check-line");
    const radio = h("input");
    radio.type = "radio";
    radio.name = "injection_time_scope";
    radio.value = value;
    item.append(radio, h("span", "", label));
    form.querySelector("#timeScopes").append(item);
  }
  for (const { value, label } of options.injection_content_fields) {
    const item = button(label, "field-chip", () => {
      const selected = new Set(draft.injection_content_fields);
      if (selected.has(value)) selected.delete(value);
      else selected.add(value);
      draft.injection_content_fields = options.injection_content_fields
        .map((field) => field.value).filter((key) => selected.has(key));
      render();
    });
    item.value = value;
    fields.append(item);
  }
  form.querySelector("#selectAll").onclick = () => {
    draft.injection_content_fields = options.injection_content_fields.map((field) => field.value);
    render();
  };
  form.querySelector("#clearAll").onclick = () => {
    draft.injection_content_fields = [];
    render();
  };
  form.querySelector("#addSession").onclick = () => addSessions(input.value);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing) {
      event.preventDefault();
      addSessions(input.value);
    }
  });
  input.addEventListener("paste", (event) => {
    const pasted = event.clipboardData.getData("text");
    if (/[\r\n]/.test(pasted)) {
      event.preventDefault();
      addSessions([input.value, pasted].join("\n"));
    }
  });
  form.addEventListener("input", render);
  form.addEventListener("submit", (event) => event.preventDefault());
}

function addSessions(value) {
  const entries = value.split(/[\r\n]+/).map((s) => s.trim()).filter(Boolean);
  draft.session_list = [...new Set([...draft.session_list, ...entries])];
  input.value = "";
  renderSessions();
  render();
}

function renderSessions() {
  list.replaceChildren();
  for (const entry of draft.session_list) {
    const row = h("span", "chip");
    const remove = button("×", "text-btn", () => {
      draft.session_list = draft.session_list.filter((s) => s !== entry);
      renderSessions();
      render();
    });
    remove.setAttribute("aria-label", "移除 " + entry);
    row.append(h("span", "", entry), remove);
    list.append(row);
  }
}

export function render() {
  if (!saved) {
    updateFormActions(false, false);
    return;
  }
  const weather = draft.weather_forecast;
  const forecast = weather.mode === "forecast";
  weather.place = place.value;
  weather.enabled = forecast;
  select("#sessionModes", draft.session_list_mode);
  select("#injectionModes", draft.injection_mode);
  select("#weatherModes", weather.mode);
  select("#fallbackPolicies", weather.fallback_policy);
  form.querySelector("#sessionEditor").disabled = draft.session_list_mode === "none";
  form.querySelector("#addSession").disabled = !input.value.trim();

  draft.history_reference_days = reference.valueAsNumber;
  draft.history_retention_days = permanent.checked ? -1 : retention.valueAsNumber;
  form.querySelector("#dayCount").textContent = reference.value + " 天";
  form.querySelector("#retentionRow").hidden = permanent.checked;
  retention.disabled = permanent.checked;
  const hint = form.querySelector("#retentionHint");
  hint.hidden = permanent.checked || !retention.validity.valid ||
    draft.history_retention_days >= draft.history_reference_days;
  hint.textContent = "实际至少保留 " + reference.value + " 天";
  draft.injection_time_scope = form.elements.injection_time_scope.value;
  for (const chip of fields.children) {
    chip.setAttribute("aria-pressed", String(draft.injection_content_fields.includes(chip.value)));
  }
  place.disabled = !forecast;
  const missing = forecast && !place.value.trim();
  place.setAttribute("aria-invalid", String(missing));
  form.querySelector("#placeError").hidden = !missing;
  for (const item of form.querySelectorAll("#fallbackPolicies button")) {
    item.disabled = !forecast;
  }
  dirty = Boolean(input.value.trim()) || JSON.stringify(draft) !== JSON.stringify(saved);
  updateFormActions(true, dirty, !missing && retention.validity.valid);
}

export function reset() {
  draft = structuredClone(saved);
  input.value = "";
  reference.value = draft.history_reference_days;
  permanent.checked = draft.history_retention_days === -1;
  retention.value = permanent.checked ? reference.value : draft.history_retention_days;
  form.elements.injection_time_scope.value = draft.injection_time_scope;
  place.value = draft.weather_forecast.place;
  renderSessions();
  form.hidden = false;
  render();
}

export async function read() {
  saved = await api.getConfig();
  reset();
}

export async function save() {
  if (input.value.trim()) addSessions(input.value);
  const { message, ...values } = await api.saveConfig(draft);
  saved = values;
  reset();
  return message;
}
