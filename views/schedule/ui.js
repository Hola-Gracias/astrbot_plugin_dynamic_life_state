import { app, text } from "./state.js";

export const els = {
  sideNav: document.getElementById("sideNav"),
  sideToday: document.getElementById("sideToday"),
  sideMeta: document.getElementById("sideMeta"),
  heroTitle: document.getElementById("heroTitle"),
  refreshBtn: document.getElementById("refreshBtn"),
  scheduleSection: document.getElementById("scheduleSection"),
  customSection: document.getElementById("customSection"),
  modeSwitch: document.getElementById("modeSwitch"),
  tabSwitch: document.getElementById("tabSwitch"),
  prevBtn: document.getElementById("prevBtn"),
  nextBtn: document.getElementById("nextBtn"),
  todayBtn: document.getElementById("todayBtn"),
  dateBtn: document.getElementById("dateBtn"),
  dateLabel: document.getElementById("dateLabel"),
  calendar: document.getElementById("calendar"),
  calTitle: document.getElementById("calTitle"),
  calGrid: document.getElementById("calGrid"),
  editIdle: document.getElementById("editIdle"),
  editActive: document.getElementById("editActive"),
  editBtn: document.getElementById("editBtn"),
  saveBtn: document.getElementById("saveBtn"),
  cancelBtn: document.getElementById("cancelBtn"),
  dirtyPill: document.getElementById("dirtyPill"),
  globalError: document.getElementById("globalError"),
  loadingState: document.getElementById("loadingState"),
  schedulePanel: document.getElementById("schedulePanel"),
  plansPanel: document.getElementById("plansPanel"),
  weatherPanel: document.getElementById("weatherPanel"),
  customForm: document.getElementById("customForm"),
  routineInput: document.getElementById("routineInput"),
  stylePreferencesInput: document.getElementById("stylePreferencesInput"),
  routineCount: document.getElementById("routineCount"),
  styleCount: document.getElementById("styleCount"),
  customSavedPill: document.getElementById("customSavedPill"),
  saveCustomBtn: document.getElementById("saveCustomBtn"),
  resetCustomBtn: document.getElementById("resetCustomBtn"),
  toast: document.getElementById("toast"),
  confirmDialog: document.getElementById("confirmDialog"),
  confirmMessage: document.getElementById("confirmMessage"),
  confirmOk: document.getElementById("confirmOk"),
  confirmCancel: document.getElementById("confirmCancel"),
};

export function h(tag, className, value) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (value != null) {
    node.textContent = value;
  }
  return node;
}

export function button(label, className, onClick, title) {
  const node = h("button", className, label);
  node.type = "button";
  if (title) {
    node.title = title;
  }
  node.addEventListener("click", onClick);
  return node;
}

export function fieldWrap(label, control, extraClass) {
  const wrap = h("label", "field" + (extraClass ? " " + extraClass : ""));
  wrap.append(h("span", "", label), control);
  return wrap;
}

let confirmResolver = null;
let toastTimer = 0;

export function bindConfirm() {
  els.confirmOk.addEventListener("click", () => settleConfirm(true));
  els.confirmCancel.addEventListener("click", () => settleConfirm(false));
  els.confirmDialog
    .querySelector("[data-modal='backdrop']")
    .addEventListener("click", () => settleConfirm(false));
}

/* ------------------------------------------------------------------ */
/* 弹窗、提示                                                          */
/* ------------------------------------------------------------------ */

export function askConfirm(message, okLabel) {
  return new Promise((resolve) => {
    if (confirmResolver) {
      confirmResolver(false);
      confirmResolver = null;
    }
    confirmResolver = resolve;
    els.confirmMessage.textContent = message;
    els.confirmOk.textContent = okLabel || "确定";
    els.confirmDialog.hidden = false;
    window.setTimeout(() => els.confirmOk.focus(), 0);
  });
}

export function settleConfirm(value) {
  const resolver = confirmResolver;
  confirmResolver = null;
  els.confirmDialog.hidden = true;
  if (resolver) {
    resolver(value);
  }
}

export function showToast(message, isError) {
  if (!message) {
    return;
  }
  els.toast.textContent = message;
  els.toast.classList.toggle("toast--error", Boolean(isError));
  els.toast.hidden = false;
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => {
    els.toast.hidden = true;
  }, 3000);
}

export function explainErrorMessage(message) {
  const value = text(message);
  if (value.includes("未找到该路由")) {
    return "插件后端接口还没有注册。通常是因为 AstrBot 仍在运行旧插件代码：请在「插件管理 → 动态生活状态」点击「重载」（不是刷新网页），然后刷新本页。";
  }
  return value || "操作失败，请稍后重试。";
}

export function showError(message) {
  if (!message) {
    els.globalError.hidden = true;
    els.globalError.textContent = "";
    return;
  }
  els.globalError.textContent = message;
  els.globalError.hidden = false;
}

/* ------------------------------------------------------------------ */
/* 构建小组件                                                          */
/* ------------------------------------------------------------------ */

export function pill(label, tone) {
  return h("span", "pill pill--" + (tone || "muted"), label);
}

export function setPill(node, label, tone) {
  node.className = "pill pill--" + (tone || "muted");
  node.textContent = label;
}

export function panelHead(eyebrow, title, rightNodes, inlineNodes) {
  const head = h("div", "panel__head");
  if (eyebrow || title) {
    const left = h("div", "panel__head-text");
    if (eyebrow) {
      left.append(h("p", "panel__eyebrow", eyebrow));
    }
    if (title) {
      left.append(h("h2", "", title));
    }
    const inline = h("div", "panel__head-inline");
    for (const node of inlineNodes || []) {
      if (node) {
        inline.append(node);
      }
    }
    if (inline.childElementCount) {
      left.classList.add("panel__head-text--inline");
      left.append(inline);
    }
    head.append(left);
  }
  const right = h("div", "panel__actions");
  for (const node of rightNodes || []) {
    if (node) {
      right.append(node);
    }
  }
  if (right.childElementCount) {
    head.append(right);
  }
  return head;
}

export function infoBox(message, tone) {
  return h("div", "alert alert--" + (tone || "info"), message);
}

export function updateEditActions(dirty, canSave) {
  els.saveBtn.disabled = app.saving || !canSave;
  els.dirtyPill.hidden = !dirty;
}
