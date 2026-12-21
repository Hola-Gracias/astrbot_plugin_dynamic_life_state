import { app, pad2, shiftDate, text, weekdayOf } from "./state.js";
import { els, h } from "./ui.js";

let calendarMonth = "";

export function bindCalendar(requestDate) {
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
  els.calGrid.addEventListener("click", (event) => {
    const day = event.target.closest("[data-date]");
    if (day) {
      requestDate(day.dataset.date);
    }
  });
  els.calendar.addEventListener("click", (event) => {
    const control = event.target.closest("[data-cal]");
    if (!control) {
      return;
    }
    event.stopPropagation();
    shiftCalendarMonth(control.dataset.cal === "prev" ? -1 : 1);
  });
  document.addEventListener("click", (event) => {
    if (
      !els.calendar.hidden &&
      !els.calendar.contains(event.target) &&
      !els.dateBtn.contains(event.target)
    ) {
      openCalendar(false);
    }
  });
  window.addEventListener("resize", () => openCalendar(false));
}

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

export function renderCalendar() {
  if (els.calendar.hidden) {
    return;
  }
  const parts = text(calendarMonth).split("-").map(Number);
  if (parts.length !== 2 || parts.some((item) => Number.isNaN(item))) {
    return;
  }
  els.calTitle.textContent = parts[0] + " 年 " + parts[1] + " 月";
  els.calGrid.replaceChildren();
  for (const iso of calendarCells(calendarMonth)) {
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
    els.calGrid.append(node);
  }
}

export function openCalendar(open) {
  const shouldOpen = open == null ? els.calendar.hidden : Boolean(open);
  if (shouldOpen && !app.date) {
    return;
  }
  els.calendar.hidden = !shouldOpen;
  els.dateBtn.setAttribute("aria-expanded", String(shouldOpen));
  if (shouldOpen) {
    calendarMonth = app.date.slice(0, 7);
    renderCalendar();
  }
}

function shiftCalendarMonth(delta) {
  const parts = text(calendarMonth).split("-").map(Number);
  if (parts.length !== 2) {
    return;
  }
  const value = new Date(Date.UTC(parts[0], parts[1] - 1 + delta, 1));
  calendarMonth =
    value.getUTCFullYear() + "-" + pad2(value.getUTCMonth() + 1);
  renderCalendar();
}
