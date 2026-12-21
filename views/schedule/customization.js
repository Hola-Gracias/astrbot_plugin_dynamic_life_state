import { api } from "./api.js";
import { app, text } from "./state.js";
import { els, updateFormActions } from "./ui.js";

let custom = null;
export let dirty = false;

export function bind(saveCurrent) {
  els.routineInput.maxLength = app.meta.limits.customization;
  els.stylePreferencesInput.maxLength = app.meta.limits.customization;
  els.customForm.addEventListener("input", render);
  els.customForm.addEventListener("submit", (event) => {
    event.preventDefault();
    saveCurrent();
  });
}

export async function read() {
  custom = await api.getCustomization();
  reset();
}

export function reset() {
  els.routineInput.value = text(custom.routine_skeleton);
  els.stylePreferencesInput.value = text(custom.style_preferences);
  render();
}

export function render() {
  const limit = app.meta.limits.customization;
  for (const [node, count] of [
    [els.routineInput, els.routineCount],
    [els.stylePreferencesInput, els.styleCount],
  ]) {
    if (node.offsetParent) {
      node.style.height = "auto";
      node.style.height = node.scrollHeight + "px";
    }
    count.textContent = [...node.value].length + " / " + limit;
  }
  dirty = Boolean(custom) && (
    els.routineInput.value !== custom.routine_skeleton ||
    els.stylePreferencesInput.value !== custom.style_preferences
  );
  updateFormActions(Boolean(custom), dirty);
}

export async function save() {
  custom = await api.saveCustomization({
    routine_skeleton: els.routineInput.value,
    style_preferences: els.stylePreferencesInput.value,
  });
  reset();
  return "生成定制已保存。";
}
