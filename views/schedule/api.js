let bridge;

export async function connect(onContext) {
  bridge = window.AstrBotPluginView;
  if (!bridge) {
    throw new Error(
      "无法连接到 AstrBot WebUI 桥接，请从插件详情页或左侧导航打开本页面。"
    );
  }
  await bridge.ready();
  // AstrBot immediately delivers the current context to new subscribers.
  const unsubscribe = bridge.onContext(onContext);
  window.addEventListener("pagehide", (event) => {
    if (!event.persisted) {
      unsubscribe();
    }
  });
}

export const api = {
  meta: () => bridge.apiGet("schedule/meta"),
  getSchedule: (params) => bridge.apiGet("schedule/state", params),
  getBotView: (params) => bridge.apiGet("schedule/bot_view", params),
  saveSchedule: (body) => bridge.apiPost("schedule/save", body),
  saveWeather: (body) => bridge.apiPost("schedule/weather/save", body),
  resetWeather: (body) => bridge.apiPost("schedule/weather/reset", body),
  refreshWeather: (body) => bridge.apiPost("schedule/weather/refresh", body),
  getConfig: () => bridge.apiGet("config/get"),
  saveConfig: (body) => bridge.apiPost("config/save", body),
  getPlans: () => bridge.apiGet("plans/list"),
  savePlan: (body) => bridge.apiPost("plans/save", body),
  deletePlan: (body) => bridge.apiPost("plans/delete", body),
  restorePlan: (body) => bridge.apiPost("plans/restore", body),
  getCustomization: () => bridge.apiGet("customization/get"),
  saveCustomization: (body) => bridge.apiPost("customization/save", body),
};
