# AGENTS.md —— `antigravity-cn` AI 自助执行规范与标准操作规程（SOP）

> 本文件供运行在本仓库中的任何 AI 助手（**包括直接在 Antigravity App 内运行的用户自身 AI**、Claude Code、Codex、OpenCode 等）自动读取并严格遵守。请按下方强制顺序执行，**禁止跳步、禁止隐瞒系统修改、禁止擅自关闭或重启用户的 Antigravity App**。

---

## 一、核心原则声明（向用户讲清楚的三条底线）

1. **是否修改二进制代码？—— 绝对不修改（Zero Binary Modification）**
   - 本仓库 **不会修改** Antigravity 客户端的任何可执行二进制文件、`Antigravity.app` 包体、Windows `.exe` 或 `app.asar`。
   - 官方代码签名、macOS Apple 公证（Notarization / Gatekeeper）、Keychain 登录状态与官方自动更新机制保持 **100% 完整原样**。
2. **绝不触碰用户的对话轨迹文件与隐私资产**
   - 本流程 **严禁读取、修改、移动或删除** 用户的任何 Antigravity 对话轨迹（例如 `~/.gemini/antigravity*/conversations/`、`conversation_summaries.db*`、`brain/`、`annotations/`）、系统钥匙串登录凭据或用户的项目源代码。
3. **既然不改二进制，为什么能生效？为什么需要一个后台服务？**
   - Antigravity 安装包（`v2.41.1+`）内置了包含 `6,957` 条官方简体中文文案的 `i18n/zh-CN.json`（位于 `language_server` 尾部嵌入式压缩包中），但服务端在线开关目前默认下发 `enable-i18n: disabled=true`。
   - 本工具采取零改包方案：在不改动客户端文件的前提下，通过读取 `app_storage.json` 开关 + 受隔离保护的登录环境变量 `AGY_DEV_UI_URL`（仅作用于 Antigravity 客户端内部启动解析环境，不污染普通终端与 CLI），把前端资源导向本机 **`127.0.0.1:18769` 轻量回环微服**；该微服从用户本机官方 `language_server` 中按需直读原生中文语言包，仅在内存响应 `index.html` 的 `</head>` 前附加最小引导脚本开启开关。
   - **因为每次打开 Antigravity App 都需要由该本地微服响应前端请求**，因此安装过程会配置一个**持久化开机/登录自启动后台服务**（macOS 使用 `launchd` `LaunchAgent`；Linux 使用 `systemd --user`；Windows 使用登录自启后台脚本）。**执行前和执行后都必须将该服务的存在、用途、端口和卸载方法明确告知用户。**
4. **支持在 Antigravity 内由 Antigravity 自身 AI 执行**
   - 当用户把本仓库文件夹直接在 Antigravity App 中打开，并要求您（Antigravity 内置 AI）协助完成中文化时，本流程原生完全适配，但您必须严格遵守下方 Step 4 的**禁止自杀重启红线**。

---

## 二、强制五步执行 SOP（严禁颠倒或跳过任意步骤）

### Step 0 · 执行前汇报与用户确认（⛔ 未确认前禁止改动任何文件）

1. 先运行只读预检命令（此命令不会修改任何磁盘配置或注册表）：
   ```bash
   python3 antigravity-cn.py plan
   ```
   （或使用 `python3 antigravity-cn.py plan --json` 获取结构化详情。）
2. 若当前位于 macOS 且 `plan` 输出了 **`⚠️ 目录提醒`**（说明用户将仓库放在了受 macOS 隐私保护的 `Downloads`、`Desktop` 或 `Documents` 目录内），请第一时间提醒用户建议先将仓库移到普通目录（例如 `~/Antigravity-Chinese-GUI`），防止 `launchd` 后台自启动读取仓库内脚本时被 macOS 隐私权限拦截。
3. **用通俗完整的中文向用户汇报以下 5 项清单，并停下来等待用户明确确认**：
   - **二进制安全确认**：明确告知不会修改任何 Antigravity 二进制与 `.app`/`app.asar`，直接复用客户端内置的官方中文语言包；
   - **备份落盘位置**：所有即将修改的原文件会在改动前完整备份到本仓库内的 `docs/backups/<run-id>/`（并做 SHA-256 校验）；
   - **日志与审计落盘位置**：所有修改日志与服务日志统一记录在本仓库 `docs/logs/`，最终审计档案写入本仓库 `docs/audit/`，运行配置保存在 `docs/state/`（**不会往用户家目录散落私人 `.bak` 或配置目录**）；
   - **拟修改的外部最小系统项**：列出 `plan` 报告中的具体 `app_storage.json` 路径及仅增加的 1 个 JSON 键、受 `ANTIGRAVITY_RESOLVING_ENVIRONMENT` 隔离的 Shell 启动文件（或 Windows `HKCU\Environment`）；
   - **⚠️ 持久化开机自启动服务告知**：明确告知将注册开机/登录自动运行的本地回环守护服务（macOS 为 `~/Library/LaunchAgents/io.antigravity.cn.plist`，含 `RunAtLoad=true` & `KeepAlive=true`；Linux 为 `systemd --user` `antigravity-cn.service`；Windows 为开机启动 `antigravity-cn.vbs`），监听 `127.0.0.1:18769`（不对外网开放），启用期间请勿移动或删除仓库目录，并说明随时可用 `./uninstall.sh` 停用删除。
4. **必须等待用户回复确认后，才可进入 Step 1。**

---

### Step 1 · 提前备份并确认备份完成（⛔ 严禁跳过备份直接修改）

1. 在用户明确同意后，执行安装（或对应操作）：
   - macOS / Linux：
     ```bash
     ./install.sh --yes
     ```
   - Windows PowerShell：
     ```powershell
     .\install.ps1 -Yes
     ```
2. 工具内部会在修改任何文件之前**最先执行 Step 1 备份阶段**：将所有受影响原文件（`app_storage.json`、每个将修改的 Shell 配置文件、既有自启动服务描述文件等）拷贝至 `docs/backups/<run-id>/`，逐个回读核验字节大小与 SHA-256 并写入 `docs/backups/<run-id>/manifest.json`（确认全部通过才进入写入；若任意一项校验失败则立刻中止并报错退出 `5`）。
3. AI 应核验终端输出或 `docs/logs/install-*.log`，确认备份日志显示 `Verified` 且 `manifest.json` 已存在，再汇报后续结果。

---

### Step 2 · 执行修改与持久化自启服务安装（统一归档于仓库 `docs/`）

CLI 将在确认备份完成后自动执行：
1. 若检测到旧版本留在家目录的 `*.antigravity-cn.bak` 或 `~/.config/antigravity-cn/`，先备份进 `docs/backups/` 再清理干净；
2. 原子更新 `app_storage.json`（仅设置 `enable-i18n: true`，完整保留其余配置）与条件环境变量块；
3. 注册并启动持久化开机自启动回环服务（macOS 使用 `launchctl bootout` + `launchctl bootstrap` 注册 `io.antigravity.cn`；服务运行日志直接输出到本仓库 `docs/logs/server.out.log` 与 `docs/logs/server.err.log`，当前配置保存在 `docs/state/config.json`），并等待 `http://127.0.0.1:<port>/__antigravity_cn_health__` 就绪验证通过。

---

### Step 3 · 运行全量体检并核对最终可审计记录

1. 执行 5 项端到端健康自检：
   ```bash
   python3 antigravity-cn.py doctor
   ```
   确认全部输出 `[PASS]` 与 `[OK] All antigravity-cn self-checks passed.`。
2. 检查并读取本仓库自动写入的可审计记录：
   - 最新可读审计报告：`docs/audit/latest.md`（对应结构化数据：`docs/audit/latest.json`）
   - 最新操作日志：`docs/logs/<run-id>.log`
   - 最新备份清单：`docs/backups/<run-id>/manifest.json`
3. 确认上述记录已完整写明「到底改了什么」「备份了什么（含 SHA-256）」「持久化服务状态、端口与管理命令」「所有相关文件都在哪里」。

---

### Step 4 · ⛔ 停下来并提示用户手动重启 Antigravity App（禁止自杀重启）

1. **红线禁忌**：
   - **绝对禁止 AI 自行执行** `killall Antigravity`、`pkill`、`osascript -e 'tell application "Antigravity" to quit'`、`taskkill`、`open -a Antigravity` 等任何关闭或重启 Antigravity App 的操作！
   - 若您正运行在 Antigravity 内部会话中，关闭 App 会立即终止 AI 自身与用户的会话并丢失最后回复。
2. **向用户输出完整可审计收尾汇报，并在这里停下来**：
   - 告知用户本次改动全部严格遵循**零修改二进制**；
   - 列出本次实际修改文件、仓库内备份路径（`docs/backups/<run-id>/`）、操作与服务日志路径（`docs/logs/`）、审计报告路径（`docs/audit/latest.md`）以及持久化开机自启动服务详情和卸载还原命令；
   - 明确提示用户执行最后一步：
     > **请您手动先完全退出 Antigravity App（macOS 请按 `Command + Q`，Windows / Linux 请彻底退出主窗口与后台托盘），然后再手动重新打开 Antigravity App，即可使用官方简体中文界面。**

---

## 三、排障与事后审计指南（供未来接手 AI 查阅）

当用户反馈中文化失效、想还原原始状态或排查异常时，请按以下只读顺序审计，不得盲改家目录或二进制：

1. 首先读取最新审计报告与运行日志：
   - `docs/audit/latest.md`（掌握全部改动清单、备份目录与自启服务注册路径）
   - `docs/logs/` 中最新的 `install-*.log` 与 `server.err.log`
2. 运行诊断命令（不改磁盘）：
   ```bash
   python3 antigravity-cn.py status --json
   python3 antigravity-cn.py doctor
   ```
3. 如需精确回滚或卸载（必须先向用户汇报并获确认后执行）：
   - 按备份快照逐字节还原全部修改并停用自启服务：
     ```bash
     python3 antigravity-cn.py restore --backup latest --yes
     ```
   - 或卸载所有配置与开机自启服务：
     ```bash
     ./uninstall.sh --yes
     ```
     （如需连同 `docs/{backups,logs,audit,state}` 个人数据一并清空，经用户确认后可传 `--purge`。）

---

<!-- Antigravity 工作区规则自动发现摘要（保持与本 SOP 同步） -->
@.agents/rules/antigravity-cn.md
