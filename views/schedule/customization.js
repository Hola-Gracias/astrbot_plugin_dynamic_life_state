import { api } from "./api.js";
import { app, text } from "./state.js";
import {
  askConfirm, els, explainErrorMessage, setPill, showError, showToast,
} from "./ui.js";

let custom = null;
export let dirty = false;

export function bind(saveCurrent) {
  els.routineInput.maxLength = app.meta.limits.customization;
  els.stylePreferencesInput.maxLength = app.meta.limits.customization;
  els.customForm.addEventListener("input", markCustomDirty);
  els.customForm.addEventListener("submit", (event) => {
    event.preventDefault();
    saveCurrent();
  });
  els.resetCustomBtn.addEventListener("click", resetCustom);
}

export function isLoaded() {
  return custom !== null;
}

export async function read() {
  setCustom(await api.getCustomization());
  restoreCustomInputs();
}

function setCustom(data) {
  custom = {
    routine_skeleton: text(data.routine_skeleton),
    style_preferences: text(data.style_preferences),
  };
  dirty = false;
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
  if (!custom) {
    return;
  }
  els.routineInput.value = custom.routine_skeleton;
  els.stylePreferencesInput.value = custom.style_preferences;
  dirty = false;
  render();
}

export async function guard() {
  if (!dirty) {
    return true;
  }
  if (!(await askConfirm("有未保存的定制修改，确定放弃吗？", "放弃修改"))) {
    return false;
  }
  restoreCustomInputs();
  return true;
}

function customValues() {
  return {
    routine_skeleton: els.routineInput.value,
    style_preferences: els.stylePreferencesInput.value,
  };
}

export function render() {
  const limit = app.meta.limits.customization;
  fitCustomTextareas();
  els.routineCount.textContent = [...els.routineInput.value].length + " / " + limit;
  els.styleCount.textContent =
    [...els.stylePreferencesInput.value].length + " / " + limit;

  if (!custom) {
    setPill(els.customSavedPill, app.loading ? "读取中…" : "未读取", "muted");
  } else if (dirty) {
    setPill(els.customSavedPill, "有未保存修改", "warn");
  } else {
    setPill(els.customSavedPill, "已保存", "ok");
  }
  els.saveCustomBtn.disabled = !dirty || app.saving;
  els.resetCustomBtn.disabled = !dirty || app.saving;
}

function markCustomDirty() {
  if (!custom) {
    return;
  }
  dirty =
    els.routineInput.value !== custom.routine_skeleton ||
    els.stylePreferencesInput.value !== custom.style_preferences;
  render();
}

export async function save() {
  if (app.saving || !dirty) {
    return;
  }
  app.saving = true;
  showError("");
  render();
  try {
    setCustom(await api.saveCustomization(customValues()));
    showToast("生成定制已保存。");
  } catch (error) {
    showError(explainErrorMessage(error && error.message));
    showToast("保存生成定制失败。", true);
  } finally {
    app.saving = false;
    render();
  }
}

function resetCustom() {
  restoreCustomInputs();
  showToast("已还原为上次保存的内容。");
}
