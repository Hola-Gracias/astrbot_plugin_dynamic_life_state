import { api } from "./api.js";
import { app, dayPrefix, fieldVisible, text } from "./state.js";
import {
  askConfirm, button, els, explainErrorMessage, fieldWrap, h, infoBox,
  panelHead, pill, showError, showToast, updateEditActions,
} from "./ui.js";

/* 规划页签：生效规划、编辑表单、启停删除与归档恢复。 */

let planList = { active: [], archived: [] };
let planForm = null;
let planError = "";
let renderChrome;
let archiveOpen = false;
let reloadDay;
export let dirty = false;

export async function beginEdit(reload, updateChrome) {
  renderChrome = updateChrome;
  reloadDay = reload;
  await readPlans();
}

export function discard() {
  planForm = null;
  planError = "";
  dirty = false;
}

export function renderActions() {
  els.saveBtn.hidden = !planForm || (!dirty && planForm.mode !== "restore");
  updateEditActions(dirty, !app.saving);
}

function refreshEditor() {
  renderActions();
  els.plansPanel.replaceChildren(render());
}

async function readPlans() {
  const data = await api.getPlans();
  planList = {
    active: Array.isArray(data.active_plans) ? data.active_plans : [],
    archived: Array.isArray(data.archived_plans) ? data.archived_plans : [],
  };
  if (data.today) {
    app.today = text(data.today);
  }
}

export function render() {
  if (app.editing) {
    return renderPlansEditor();
  }
  const panel = h("section", "panel panel--pad");
  const visible = fieldVisible("long_term_plans");
  const plans =
    app.payload && Array.isArray(app.payload.active_plans)
      ? app.payload.active_plans
      : [];
  panel.append(
    panelHead(
      null,
      dayPrefix() + " · 生效规划",
      [
        visible ? pill(plans.length + " 条", "muted") : null,
        !visible ? pill("对 Bot 隐藏", "warn") : null,
      ]
    )
  );
  if (!visible) {
    panel.append(infoBox("当前配置对 Bot 隐藏，切至全量可查看"));
    return panel;
  }
  if (!plans.length) {
    panel.append(infoBox("该日期没有生效的规划。"));
    return panel;
  }
  const list = h("div", "plan-list");
  for (const plan of plans) {
    list.append(planCard(plan, { editable: false }));
  }
  panel.append(list);
  return panel;
}

function planPhase(plan) {
  if (plan.status === "ended") {
    return { label: "已归档", tone: "muted" };
  }
  if (!plan.enabled) {
    return { label: "已停用", tone: "muted" };
  }
  if (plan.start_date > app.today) {
    return { label: "待开始", tone: "warn" };
  }
  if (plan.end_date && plan.end_date < app.today) {
    return { label: "已结束", tone: "muted" };
  }
  return { label: "进行中", tone: "ok" };
}

function planDuration(plan) {
  const target = plan.start_date > app.today ? plan.start_date : plan.end_date;
  if (!target) {
    return "";
  }
  const days = Math.round(
    (Date.parse(target + "T00:00:00Z") -
      Date.parse(app.today + "T00:00:00Z")) /
      86400000
  );
  const prefix = plan.start_date > app.today ? "距开始" : "距截止";
  return " · " + prefix + " " + Math.abs(days) + " 天";
}

function planCard(plan, options) {
  const opts = options || {};
  const card = h("article", "plan-card");
  const head = h("div", "plan-card__head");
  head.append(h("h3", "", plan.title));
  const phase = opts.archived
    ? { label: "已归档", tone: "muted" }
    : opts.editable
      ? planPhase(plan)
      : { label: "生效中", tone: "ok" };
  head.append(pill(phase.label, phase.tone));
  card.append(head);

  let range = plan.start_date + " 至 " + (plan.end_date || "长期");
  if (!opts.archived) {
    range += planDuration(plan);
  }
  card.append(h("p", "plan-card__meta", range));
  if (plan.detail) {
    card.append(h("p", "plan-card__detail", plan.detail));
  }

  if (opts.editable) {
    const actions = h("div", "panel__actions");
    const toggle = button(
      plan.enabled ? "停用" : "启用",
      "btn btn--ghost btn--sm",
      () =>
        planAction(
          api.savePlan,
          { ...plan, enabled: !plan.enabled },
          plan.enabled ? "规划已停用。" : "规划已启用。"
        )
    );
    const edit = button("编辑", "btn btn--ghost btn--sm", () => {
      planForm = {
        mode: "save",
        id: plan.id,
        title: plan.title,
        detail: plan.detail,
        start_date: plan.start_date,
        end_date: plan.end_date,
        enabled: Boolean(plan.enabled),
      };
      planError = "";
      dirty = false;
      refreshEditor();
    });
    const remove = button("删除", "btn btn--danger btn--sm", async () => {
      if (await askConfirm("删除规划「" + plan.title + "」？", "删除")) {
        planAction(api.deletePlan, { id: plan.id }, "规划已删除。");
      }
    });
    actions.append(toggle, edit, remove);
    card.append(actions);
  }

  if (opts.archived && opts.editable) {
    const actions = h("div", "panel__actions");
    actions.append(
      button("延期恢复", "btn btn--ghost btn--sm", () => {
        planForm = {
          mode: "restore",
          id: plan.id,
          title: plan.title,
          detail: plan.detail,
          start_date: plan.start_date,
          end_date: "",
          enabled: true,
        };
        planError = "";
        dirty = false;
        refreshEditor();
      }),
      button("永久删除", "btn btn--danger btn--sm", async () => {
        if (
          await askConfirm(
            "永久删除归档规划「" + plan.title + "」？此操作不可撤销。",
            "永久删除"
          )
        ) {
          planAction(
            api.deletePlan,
            { id: plan.id, archived: true },
            "归档规划已永久删除。"
          );
        }
      })
    );
    card.append(actions);
  }
  return card;
}

function renderPlansEditor() {
  const panel = h("section", "panel panel--pad plans-editor");
  panel.append(
    panelHead(null, "规划管理", [
      pill(planList.active.length + " / " + app.meta.limits.active_plans + " 条", "muted"),
      planForm ? null : button("新建规划", "btn btn--primary btn--sm", newPlan),
    ])
  );
  panel.append(
    h(
      "p",
      "hint",
      "变更立即保存，同日最多 " + app.meta.limits.active_plans + " 条。"
    )
  );

  if (planForm) {
    panel.append(renderPlanForm(planForm));
    return panel;
  }

  if (!planList.active.length) {
    panel.append(infoBox("暂无规划，点击「新建规划」开始。"));
  } else {
    const list = h("div", "plan-list");
    for (const plan of planList.active) {
      list.append(planCard(plan, { editable: true }));
    }
    panel.append(list);
  }

  const archive = h("details", "archive");
  archive.open = archiveOpen;
  archive.addEventListener("toggle", () => {
    archiveOpen = archive.open;
  });
  archive.append(
    h("summary", "", "已归档规划（" + planList.archived.length + "）")
  );
  const archiveBody = h("div", "archive__body");
  if (!planList.archived.length) {
    archiveBody.append(h("p", "meta", "暂无归档规划。"));
  } else {
    for (const plan of planList.archived) {
      archiveBody.append(planCard(plan, { archived: true, editable: true }));
    }
  }
  archive.append(archiveBody);
  panel.append(archive);
  return panel;
}

function renderPlanForm(draft) {
  const form = document.createElement("form");
  form.className = "plan-form";
  form.id = "planForm";
  const restoring = draft.mode === "restore";
  form.append(
    h(
      "h3",
      "plan-form__title",
      restoring ? "延期恢复「" + draft.title + "」" : draft.id ? "编辑规划" : "新建规划"
    )
  );

  const title = document.createElement("input");
  title.type = "text";
  title.maxLength = app.meta.limits.title;
  title.value = draft.title;
  title.disabled = restoring;

  const detail = document.createElement("textarea");
  detail.rows = 3;
  detail.maxLength = app.meta.limits.detail;
  detail.value = draft.detail;
  detail.disabled = restoring;

  const start = document.createElement("input");
  start.type = "date";
  start.value = draft.start_date;
  start.disabled = restoring;

  const end = document.createElement("input");
  end.type = "date";
  end.value = draft.end_date;
  end.min = restoring ? app.today : draft.start_date || app.today;

  const enabled = document.createElement("input");
  enabled.type = "checkbox";
  enabled.checked = draft.enabled;
  enabled.disabled = restoring;

  const grid = h("div", "form-grid");
  const enabledField = h("div", "field field--small");
  const enabledLabel = h("label", "check-line");
  enabledLabel.append(enabled, h("span", "", "对该日期及之后生效"));
  enabledField.append(h("span", "", "启用"), enabledLabel);
  grid.append(
    fieldWrap("标题", title, "field--small"),
    fieldWrap("开始日期", start, "field--small"),
    fieldWrap("截止日期（留空表示长期）", end, "field--small"),
    enabledField,
    fieldWrap("详情", detail)
  );
  form.append(grid);

  const error = h("p", "plan-form__error", planError);
  error.hidden = !planError;
  form.append(error);

  const actions = h("div", "panel__actions");
  actions.append(
    button("取消", "btn btn--ghost btn--sm", closePlanForm)
  );
  form.append(actions);

  const markDirty = () => {
    if (draft !== planForm) {
      return;
    }
    draft.title = title.value;
    draft.detail = detail.value;
    draft.start_date = start.value;
    draft.end_date = end.value;
    draft.enabled = enabled.checked;
    dirty = true;
    planError = "";
    error.hidden = true;
    renderActions();
  };
  for (const control of [title, detail, start, end, enabled]) {
    control.addEventListener("input", markDirty);
    control.addEventListener("change", markDirty);
  }
  start.addEventListener("change", () => {
    end.min = start.value || app.today;
  });

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    submitPlanForm();
  });
  return form;
}

function newPlan() {
  planForm = {
    mode: "save",
    id: "",
    title: "",
    detail: "",
    start_date: app.today,
    end_date: "",
    enabled: true,
  };
  planError = "";
  dirty = false;
  refreshEditor();
}

export function closePlanForm() {
  if (!planForm) {
    return false;
  }
  discard();
  refreshEditor();
  return true;
}

function validatePlanForm() {
  const form = planForm;
  if (!form) {
    return "";
  }
  if (!text(form.title).trim()) {
    return "请填写规划标题。";
  }
  if ([...form.title.trim()].length > app.meta.limits.title) {
    return "规划标题最多 " + app.meta.limits.title + " 字。";
  }
  if ([...form.detail].length > app.meta.limits.detail) {
    return "规划详情最多 " + app.meta.limits.detail + " 字。";
  }
  if (form.mode !== "restore") {
    if (!form.start_date) {
      return "请选择开始日期。";
    }
    if (form.end_date && form.end_date < form.start_date) {
      return "截止日期不能早于开始日期。";
    }
  } else if (form.end_date && form.end_date < app.today) {
    return "新的截止日期不能早于今天。";
  }
  return "";
}

async function submitPlanForm() {
  if (!planForm || app.saving) {
    return false;
  }
  const error = validatePlanForm();
  if (error) {
    planError = error;
    const node = els.plansPanel.querySelector(".plan-form__error");
    if (node) {
      node.textContent = error;
      node.hidden = false;
    }
    showToast(error, true);
    return false;
  }
  const form = planForm;
  const body =
    form.mode === "restore"
      ? { id: form.id, end_date: form.end_date }
      : {
          id: form.id,
          title: form.title.trim(),
          detail: form.detail.trim(),
          start_date: form.start_date,
          end_date: form.end_date,
          enabled: form.enabled,
        };
  const request = form.mode === "restore" ? api.restorePlan : api.savePlan;
  return planAction(request, body, "规划已保存。", true);
}

async function planAction(request, body, successMessage, submitting = false) {
  if (app.saving) {
    return false;
  }
  app.saving = true;
  renderChrome();
  showError("");
  try {
    const result = await request(body);
    if (submitting) {
      discard();
    }
    await readPlans();
    await reloadDay(app.date);
    showToast(result?.message || successMessage);
    return true;
  } catch (error) {
    const message = explainErrorMessage(error.message);
    if (submitting) {
      planError = message;
    }
    showError(message);
    showToast(submitting ? message : "操作失败。", true);
    refreshEditor();
    return false;
  } finally {
    app.saving = false;
    renderChrome();
  }
}

export async function save() {
  if (app.saving) {
    return false;
  }
  return submitPlanForm();
}
