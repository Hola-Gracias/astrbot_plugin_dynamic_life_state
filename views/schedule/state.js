import { api } from "./api.js";

export const app = {
  meta: null,
  section: "schedule",
  tab: "schedule",
  mode: "default",
  date: "",
  today: "",
  tomorrow: "",
  available: new Set(),
  payload: null,
  botView: null,
  loading: false,
  saving: false,
  editing: false,
};

let loadToken = 0;

export async function loadDay(date) {
  const token = ++loadToken;
  app.loading = true;
  try {
    const params = date ? { date } : {};
    const [schedule, view] = await Promise.allSettled([
      api.getSchedule(params),
      api.getBotView(params),
    ]);
    if (token !== loadToken) {
      return false;
    }
    if (schedule.status === "rejected") {
      throw schedule.reason;
    }
    const payload = schedule.value;
    app.payload = payload;
    app.botView = view.value || payload.bot_view || {
      has_state: Boolean(payload.state),
      daily: {},
      slices: [],
      preview_text: "",
    };
    const nextDate = text(payload.date) || app.today;
    const dateChanged = nextDate !== app.date;
    app.date = nextDate;
    app.today = text(payload.today) || app.today;
    app.tomorrow = text(payload.tomorrow) || shiftDate(app.today, 1);
    app.available = new Set(
      Array.isArray(payload.available_dates) ? payload.available_dates : []
    );
    if (!app.editing) {
      if (payload.is_history) {
        app.mode = "full";
      } else if (dateChanged) {
        app.mode = "default";
      }
    }
    return true;
  } catch (error) {
    app.payload = null;
    app.botView = null;
    throw error;
  } finally {
    if (token === loadToken) {
      app.loading = false;
    }
  }
}

export function fieldVisible(key) {
  const fields = app.botView?.content_fields;
  return app.mode === "full" || !Array.isArray(fields) || fields.includes(key);
}

export function dayPrefix() {
  if (!app.payload) {
    return "今日";
  }
  if (app.payload.is_today) {
    return "今日";
  }
  if (app.payload.is_tomorrow) {
    return "明日";
  }
  return "历史";
}

export function weatherIcon(condition) {
  const value = text(condition);
  if (app.meta && app.meta.weather_icons) {
    for (const key of Object.keys(app.meta.weather_icons)) {
      if (value.includes(key)) {
        return app.meta.weather_icons[key];
      }
    }
  }
  return app.meta?.weather_default_icon || "";
}

export function text(value) {
  return value == null ? "" : String(value);
}

export function pad2(value) {
  return String(value).padStart(2, "0");
}

export function weekdayOf(iso) {
  const parts = text(iso).split("-").map(Number);
  if (parts.length !== 3 || parts.some((item) => Number.isNaN(item))) {
    return "";
  }
  const names = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
  return names[new Date(Date.UTC(parts[0], parts[1] - 1, parts[2])).getUTCDay()];
}

export function shortDate(iso) {
  const parts = text(iso).split("-");
  if (parts.length !== 3) {
    return text(iso);
  }
  return parts[1] + "-" + parts[2] + " " + weekdayOf(iso);
}

export function shiftDate(iso, delta) {
  const parts = text(iso).split("-").map(Number);
  if (parts.length !== 3 || parts.some((item) => Number.isNaN(item))) {
    return iso;
  }
  const stamp = Date.UTC(parts[0], parts[1] - 1, parts[2]) + delta * 86400000;
  const value = new Date(stamp);
  return (
    value.getUTCFullYear() +
    "-" +
    pad2(value.getUTCMonth() + 1) +
    "-" +
    pad2(value.getUTCDate())
  );
}
