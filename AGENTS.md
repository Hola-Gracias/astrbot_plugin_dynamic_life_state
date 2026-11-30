# AGENTS.md

本文件为在 `astrbot_plugin_dynamic_life_state` 仓库中协作的 Agent 提供设计原则、架构红线与维护规范。具体实现细节请直接阅读源码，本文只约定**不可违背的约束与设计意图**。

## 1. 设计思想（核心心智模型）

本插件是为非工作场景下的 AstrBot Bot 提供拟人化日常状态的**独立演化轮子**，尽量不耦合、不影响 AstrBot 主程序。一切改动须遵循两个顶层抽象：

### 三层面闭环
1. **层面 1 · 生成输入（Inputs）**：决定当天如何度过的前置条件——人设、生成定制（作息/风格）、日期与节日、自然月季节与八时段天气、生效中的长期规划、来自层面 2b 的历史连续性参考，以及管理员临时要求。
2. **层面 2 · 核心产出（Core State）**：统一以北京时间 `Asia/Shanghai` 当日 `[00:00, 24:00)` 全量生成并落盘，概念上区分两条输出线：
   - **2a（面向 Bot → 供给层面 3）**：具体时间切片（`start`/`end`、日程、穿搭、可选字段）与当日概况/环境快照。
   - **2b（面向插件 → 回流层面 1）**：服务于跨日连续性的提炼摘要（当前从历史既有字段派生，不额外增加 LLM 输出字段，扩展时保持与 2a 边界清晰）。
3. **层面 3 · 按需供给（Delivery）**：根据用户配置的「时间范围」与「内容范围」实时裁剪 2a 供给 Bot（注入与 LLM Tool 共用内容范围）；管理员指令与 WebUI 全量模式可查看完整数据。**生成始终全量，投影按需裁剪。**

### 三态用户入口
- **本体插件配置页 (`_conf_schema.json`) = 配置态**：低频、静态、声明式的系统配置（Provider/Persona、会话过滤、历史天数、注入模式与投影范围、调试开关）。**能用 AstrBot 原生配置能力就不自造。**
- **插件自定义 WebUI (`pages/schedule/`) = 管理态**：中频、可视化、结构化的运行期工作台（日程状态、长期规划、天气预设、生成定制与 Bot 视角预览），不污染聊天记录。
- **会话指令 (`/dls`) = 对话态**：即时查看与手动重生成；保持既有命令签名与管理员权限，不做无故破坏。
- **铁律**：所有入口只是薄壳（Adapter），业务逻辑只在 `LifeStateService` 留一份。

## 2. 架构红线与宿主暗坑（Do Not / Must）

### 依赖与入口
- **严格单向依赖**（由 `tests/test_architecture.py` 强制门禁）：
  - `utils/` 严禁导入 `core` 或 `astrbot`（天气模型归属 `utils/weather.py`）。
  - 除根目录 `main.py` 与 `core/webui.py` 外，核心模块严禁导入 `astrbot`。时钟、日志、Provider、Persona 均通过端口注入。
- **官方入口规范**：插件主类 `DynamicLifeStatePlugin(Star)` 与全部 `@filter.*` / `@dls.command` 装饰器必须留在 `main.py`（前两个参数为 `self, event`）。`__init__` 调用 `super().__init__(context)` 且不做磁盘/网络副作用；`initialize()` 负责装配与启动调度；`terminate()` 必须关闭调度器、取消后台任务并仅注销本实例注册的路由。
- **并发与事务**：所有定时、钩子、Tool、指令与 WebUI 必须经由 `LifeStateService`。等待 LLM 期间不持有短状态锁；WebUI 写入须在短锁内检测生成锁互斥；多文件落盘必须走 `utils/io.py` 保持原子替换与失败回滚。
- **失败隔离**：`on_llm_request` 严禁阻塞等待 LLM 生成，也严禁向宿主抛未捕获异常（当天无状态时触发后台补生成并跳过本轮注入）。

### 时间、数据与兼容
- **单日具体区间**：数据层统一使用 `Asia/Shanghai` 当天不重叠的左闭右开具体区间（`00:00 <= start < end <= 24:00`，`24:00` 仅作终点，不跨天）。八个自然时段仅作映射参考表（展示标签、天气对齐与旧指令兼容查询）。
- **兼容层隔离**：所有旧格式迁移、损坏备份回滚与自然时段查询兼容必须收敛在 `core/compat.py`，严禁散落进核心模型或存储层。变更存储结构时须同步升级 `SCHEMA_VERSION` 并补充幂等迁移与失败回滚测试。

### WebUI 与 AstrBot Bridge 暗坑
- **错误响应信封**：`core/webui.py` 业务错误必须返回 **HTTP 200** + `{"status": "error", "message": "<简体中文>"}`（HTTP 4xx/5xx 会被 AstrBot bridge 吞掉具体错误信息）；成功直接返回业务字典。
- **前端脚本加载顺序**：`pages/schedule/` 采用 5 个经典脚本按顺序加载（`core.js` → `schedule.js` → `weather.js` → `plans.js` → `app.js`）并共享顶层作用域。**不要引入 ES Module `import/export` 或前端构建工具链。**
- **Bridge 懒解析**：AstrBot 宿主在 `<body>` 末尾才注入 `AstrBotPluginView` / `AstrBotPluginPage`，`bridge` 必须在 `DOMContentLoaded` 后的启动阶段懒解析，严禁在脚本顶层立即读取。
- **单一事实来源**：前端严禁硬编码自然时段、天气选项/图标、可选字段或长度上限，必须从 `schedule/meta` 获取；「当前（Bot 视角）」渲染直接消费 `schedule/bot_view`，不要在前端重写切片窗口或过滤算法。

## 3. 开发风格与验收门禁

- 本仓库是纯 AstrBot 插件包：运行依赖须同步维护在 `requirements.txt`（AstrBot 安装插件时读取）与 `pyproject.toml`。
- 语言约定：新增代码注释与日志使用英文，用户可见文案、界面文本与错误提示使用简体中文。保留既有无关注释，不要顺手批量重译旧注释。
- 每次提交前在插件根目录运行以下全部检查并确保通过：

```bash
uv sync --group dev
uv run pytest -v
uv run ruff check .
uv run ruff format --check .
for f in pages/schedule/*.js; do node --check "$f"; done
```

## 4. 文档与发版规范

文档按 AstrBot 的实际用户触点分工，写作时保持面向普通用户，少堆内部类名与实现黑话。

### CHANGELOG.md（面向 AstrBot 插件管理「更新弹窗」）
- 目标是让老用户更新插件时**第一眼看清本次改动与升级注意事项**，旧版本可按需展开查看。
- 以**版本**为单位描述相对于上一个版本的变更，而非相对于上一次提交。
- 遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.0.0/) 格式：使用 `### Added` / `### Changed` / `### Removed` / `### Fixed` / `### Migration` 等分类。
- 最新版本写在最开头（`## [x.y.z] - YYYY-MM-DD`），日期以 CHANGELOG 最新更改日期为准；历史版本全部折叠在 `<details><summary>📋 历史更新日志</summary> ... </details>` 中。
- 保留**完整**版本历史，不删除旧版本记录；文件末尾保留格式说明行。

### README.md（面向 AstrBot 插件市场「下载详情页」）
- **修改须经用户确认接受后再更新，严禁在实现功能的同时自行改动 `README.md`。**
- 面向终端用户说明功能效果、安装启用、配置与管理页用法，少写工程与内部存储细节。
- 版本变化说明仅保留**最新一个**版本，更早的移除，并引导至 `CHANGELOG.md` 查看完整历史。
