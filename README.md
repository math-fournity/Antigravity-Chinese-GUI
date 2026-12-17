# Antigravity 官方中文界面启用工具（Antigravity-Chinese-GUI）

> **非侵入式本地桥接 · 绝不修改 Antigravity App 二进制代码 · 绝不碰用户对话轨迹文件 · 全流程先备份、可回退、可审计**  
> **直接在 Antigravity App 内交给内置 AI（或本地一行命令）即可完成配置，完成后只需完全关闭 Antigravity App 再重新打开即可使用官方自带简体中文界面（内置 6,957 条官方文案）。**

---

## 一、安全承诺：为什么本工具本质上是安全的？

在决定使用任何桌面端增强工具前，您最关心的无非四件事：**会不会弄坏软件、会不会偷读聊天记录、改坏了能不能退回、到底改了什么能不能查到。** 本仓库从设计第一天起就围绕这四点立下硬边界：

1. **绝不修改 Antigravity App 的任何二进制代码**
   - 这里说的不是“不改源代码”（Antigravity 闭源），而是**绝不修改您电脑里安装好的客户端二进制文件、Executable、`Antigravity.app` 包体、Windows `.exe` 或 `app.asar`**。
   - 官方代码签名、macOS Apple 公证（Notarization / Gatekeeper）与官方后续自动更新链路 **100% 保持原厂原样**；不会出现篡改包体导致的系统提示「App 已损坏 / 移到废纸篓」或登录状态失效。
2. **绝不读取或修改用户的任何对话轨迹文件与隐私数据**
   - 本工具**完全不触碰**您的任何历史聊天记录与工作区隐私文件（包括但不限于 `~/.gemini/antigravity/conversations/` 对话轨迹、`conversation_summaries.db`、`brain/`、`annotations/` 等，以及您的系统 Keychain 登录凭据与代码项目本身）。
   - 全部代码仅使用 **Python 3.9+ 标准库**编写，零第三方依赖，源码不足两千行一眼可审，**无任何外网连接、无账号读取、无遥测上报**。
3. **修改前必先完整备份并校验，随时一键精确回退**
   - 在改动系统外部任何一行配置之前，工具会先把全部即将涉及的原文件（例如 `app_storage.json`、对应的 Shell 启动配置、原自启描述文件等）完整备份到本仓库内的 `docs/backups/<运行编号>/`，逐个计算字节数与 `SHA-256` 并写入 `manifest.json` 核验；**只要任何一项备份校验失败，会立即中止退出，绝不修改您的系统文件**。
   - 任何时候只要运行 `python3 antigravity-cn.py restore --backup latest --yes`，就能严格按改前备份快照**逐字节精确还原**（若安装后您自己又在 Shell 配置里新加了别的命令，还原时也会完整保留您的新内容）。
4. **全程日志可追踪、结果可审计，私人数据不散落家目录**
   - 所有改前备份、过程操作日志、后台服务日志与最终审计报告，全部统一保存在**本仓库自己的 `docs/` 目录**（`docs/backups/`、`docs/logs/`、`docs/audit/`、`docs/state/`），**不会往您的家目录乱塞 `.bak` 备份文件或隐藏配置文件夹**。
   - 每次执行结束都会在 `docs/audit/latest.md`（与 `latest.json`）写下一份完整可审计档案，清楚列明：**改了哪些文件、备份文件在哪、校验值是多少、后台服务运行在什么端口、怎么一键还原或停用。**

---

## 二、原理解析：为什么它相当于一个高安全性的「非侵入式外挂加载方案」？

很多用户会好奇：**既然不改客户端的任何二进制文件和 `app.asar`，中文是怎么出来的？** 讲清背后的工作机制，您就能明白为什么它只是一层轻巧、可随时抽离的非侵入式方案：

1. **官方中文语言包原本就躺在您的客户端安装包里**
   - Antigravity Desktop（`v2.41.1` 及以上版本）自带的 `language_server` 文件尾部内嵌了一套官方前端资源压缩包，里面已经原封不动包含 `i18n/zh-CN.json`（共计 **6,957 条官方简体中文界面文案**，同时还有 `zh-TW` 繁体中文、`ja` 日语等共 16 种官方语言）。
   - 目前未能直接切换中文，是因为客户端在线配置中心（Mendel）下发了禁用标记，前端代码默认把内置多语言切换入口关掉了。
2. **本工具做了什么（仅“本地只读读取 + 运行时轻量引导”）？**
   - **本地只读回环桥接**：工具只在本机回环地址 **`127.0.0.1:18769`**（仅限本机内部通信，绝不监听外网）启动一个纯 Python 标准库编写的超轻量 HTTP 服务。它会用只读方式从您电脑里官方 `language_server` 文件中提取原生前端资源到内存（绝不修改、绝不解压覆写原文件），仅在响应前端 `index.html` 页面的那一瞬间，于内存里附带几十字节的引导脚本打开前端的内存语言开关；所有界面文案 `i18n/zh-CN.json` 和 JS 资源全部原样透传官方自带版本。
   - **外部配置只写最小必要接口**：
     - 仅在 Antigravity 用户数据目录的 `app_storage.json` 中原子写入 1 个公开开关键 `jetski.developer.customFlagOverrides["enable-i18n"] = true`（您原有的其他软件设置 100% 原样保留）；
     - 写入受 `ANTIGRAVITY_RESOLVING_ENVIRONMENT` 条件门严密隔离的环境变量 `AGY_DEV_UI_URL` 与 `ANTIGRAVITY_LOCALE`——**只在 Antigravity 客户端自身启动解析登录环境时生效**，您平时打开终端、命令行或其他任何开发工具时完全处于未设置（`UNSET`）状态，零环境污染。
3. **非侵入式 vs 传统改包汉化：本质差异在哪里？**
   - 传统“改 `app.asar` 汉化包”需要解包、修改客户端内部文件并破坏原厂代码签名（在 macOS 上极易报错损坏），且官方每次小版本更新都会把修改冲毁。
   - 本方案像是在客户端外部搭了一层**只读、隔离、随用随拆的非侵入式外挂加载层**：您的 `Antigravity.app` 本体、签名、账号登录状态、历史对话轨迹自始至终保持 100% 原生无损；一旦运行 `./uninstall.sh` 或 `restore`，这层外部引导立刻撤除得干干净净，系统回到出厂原状。

---

## 三、⚠️ 重要透明告知：持久化开机自启动服务说明

正因为我们坚持**绝不修改 Antigravity 二进制代码**，每次您重启电脑后再重新打开 Antigravity App，客户端前端仍需要向 `127.0.0.1:18769` 请求本地桥接资源。因此，安装阶段会向您的操作系统注册一个**开机 / 登录自动启动的轻量持久化本地服务**：

- **各平台实现方式**：
  - **macOS（`launchd`）**：注册当前用户级 `LaunchAgent`（`~/Library/LaunchAgents/io.antigravity.cn.plist`，配置 `RunAtLoad=true` 与 `KeepAlive=true`，不带拖慢启动的后台降频参数），随登录自动就绪；服务 stdout / stderr 日志直接写入本仓库 `docs/logs/server.out.log` 与 `server.err.log`。
  - **Linux（`systemd`）**：注册用户级单元 `~/.config/systemd/user/antigravity-cn.service`（`systemctl --user enable --now`）。
  - **Windows**：写入当前用户环境变量 `HKCU\Environment`，并在用户开机启动目录生成静默启动脚本 `antigravity-cn.vbs`。
- **使用期间请注意两件事**：
  1. **保留仓库文件夹**：后台服务直接从您放置本仓库的目录启动并向仓库内 `docs/logs/` 写日志，使用中文界面期间请不要删掉或直接挪动本仓库目录（若要移动位置，先运行 `./uninstall.sh`，挪完目录后再运行一次 `./install.sh` 即可）。
  2. **macOS 存放位置建议**：在 macOS 上，强烈建议将本仓库放在例如 `~/Antigravity-Chinese-GUI` 这类普通用户目录下，**尽量避免放在 `下载（Downloads）`、`桌面（Desktop）` 或 `文稿（Documents）` 目录内**（系统隐私权限 TCC 可能会拦截后台 `launchd` 服务自动访问这些目录，命令行预览 `plan` 时也会主动提醒您）。
- **完全掌控权在您手里**：可随时用下方的 `status` / `doctor` 检查状态，或一行 `./uninstall.sh` 立即停止并删除该自启动服务。

---

## 四、快速上手：直接在 Antigravity App 当中一键实施

> **环境要求**：**Antigravity Desktop `v2.41.1` 或更高版本**（`v2.38.0` 及更早版本安装包内尚未附带 `i18n/` 中文语言包）+ **Python 3.9+**（macOS 自带 `/usr/bin/python3` 即可，无需额外安装任何第三方库）。

### 方式一（推荐）：直接在 Antigravity App 中打开本仓库，交给自带 AI 执行

本仓库已专门针对 **Antigravity 内置 AI**（以及 Claude Code 等其他编码 AI）写好了标准执行规范 [`AGENTS.md`](./AGENTS.md) 与工作区规则 [`.agents/rules/antigravity-cn.md`](./.agents/rules/antigravity-cn.md)：

1. 把本仓库下载（或克隆）到非系统隐私目录，例如：
   ```bash
   git clone https://github.com/math-fournity/Antigravity-Chinese-GUI.git ~/Antigravity-Chinese-GUI
   ```
2. **直接打开 Antigravity App**，选择打开刚才的仓库文件夹（如 `~/Antigravity-Chinese-GUI`）。
3. 在 Antigravity 内置对话框发送这一句话：
   ```text
   请先阅读仓库根目录的 AGENTS.md，严格按照 Step 0 到 Step 4 的规范帮我启用 Antigravity 官方中文界面。
   ```
4. 接下来内置 AI 会按写死的五步 SOP 透明执行：
   - **Step 0 · 执行前先汇报并等您确认**：先只读运行 `python3 antigravity-cn.py plan`（零写盘），把要修改的外部文件、仓库内 `docs/` 备份与日志路径、以及开机自启服务细节向您汇报清楚，**必须等您确认后才开始动手**；
   - **Step 1 · 先备份并校验**：改动前先把原文件完整备份到 `docs/backups/<运行编号>/` 并校验 `SHA-256`；
   - **Step 2 · 写入最小配置并启动持久化回环服务**；
   - **Step 3 · 运行 5 项全链路体检并写入可审计档案**：日志落盘至 `docs/logs/`，最终审计档案落盘至 `docs/audit/latest.md`；
   - **Step 4 · 停下来请您手动重开**：AI 绝不会自己强行杀掉 Antigravity（避免直接中断当前会话），而是在确认就绪后停下来提醒您——**您只需手动完全关掉 Antigravity App（macOS 按 `Command + Q`，Windows / Linux 彻底退出主程序与系统托盘），再重新打开 Antigravity App，就能看到官方简体中文界面！**

### 方式二：直接在终端手动运行

如果您更习惯自己在命令行执行：

#### macOS / Linux
```bash
git clone https://github.com/math-fournity/Antigravity-Chinese-GUI.git ~/Antigravity-Chinese-GUI
cd ~/Antigravity-Chinese-GUI

# 1.（可选）只读预览全部拟改动项、备份坐标与持久化服务详情（不改任何文件）
python3 antigravity-cn.py plan

# 2. 执行安装（默认会展示清单并请您输入 y 确认，随后先备份校验再配置并启动服务）
./install.sh
```
运行完成后，**完全关闭 Antigravity App（macOS 按 `Command + Q`）再重新打开**即可生效。

#### Windows (PowerShell)
```powershell
git clone https://github.com/math-fournity/Antigravity-Chinese-GUI.git $HOME\Antigravity-Chinese-GUI
cd $HOME\Antigravity-Chinese-GUI
python .\antigravity-cn.py plan
.\install.ps1
```
运行完成后，彻底退出右下角系统托盘及 Antigravity 主窗口再重新打开即可生效。

---

## 五、常用自检、切换语言、精确回退与卸载命令

```bash
# 查看当前状态、自启服务是否在线、审计文件与备份坐标
python3 antigravity-cn.py status

# 运行 5 项端到端健康体检（校验语言包、app_storage、Shell 隔离传播、回环服务与审计记录）
python3 antigravity-cn.py doctor

# 查看安装包原生自带的全部官方语言与文案条目数
python3 antigravity-cn.py locales

# 切换为其他官方内置语言（例如繁体中文 zh-TW / 日语 ja / 韩语 ko）
./install.sh --locale zh-TW --yes

# 【精确回退】按改前备份快照逐字节还原全部受影响文件并停用自启服务
python3 antigravity-cn.py restore --backup latest --yes

# 【彻底卸载】清除配置、停止并删除开机自启服务（默认保留 docs/ 审计档案以便事后查验）
./uninstall.sh

# 彻底卸载并同时清空本仓库 docs/{backups,logs,audit,state} 下的个人数据：
./uninstall.sh --purge
```

如果您的 Antigravity 安装在非默认位置，可用 `--ls-binary` 手动指定客户端位置：
```bash
./install.sh --ls-binary "/你的路径/Antigravity.app"
```

---

## 六、仓库目录结构与个人数据隔离

个人产生的备份、操作日志、服务运行状态与审计文件全部统一留在 `docs/` 下（且已在 `.gitignore` 中屏蔽，个人使用时不会把本机路径或备份推送到 Git）：

```text
Antigravity-Chinese-GUI/
├── AGENTS.md                         # 给所有 AI（含 Antigravity 自带 AI）的五步执行规范
├── .agents/rules/antigravity-cn.md   # Antigravity IDE/App 自动发现工作区规则
├── CLAUDE.md                         # Claude Code 自动发现入口
├── README.md                         # 本中文使用与安全原理说明
├── install.sh / uninstall.sh         # macOS / Linux 安装与卸载入口
├── install.ps1 / uninstall.ps1       # Windows PowerShell 安装与卸载入口
├── antigravity-cn.py                 # 统一 CLI 入口（plan / install / restore / uninstall / status / doctor / locales / serve）
├── antigravity_cn/
│   ├── audit_manager.py              # 仓内备份+SHA-256 校验、修改日志与可审计报告生成
│   ├── config_manager.py             # 跨平台探测、配置合并、隔离环境变量、精确还原与自启服务管理
│   ├── zip_ui.py                     # 只读 PK\x05\x06 EOCD 提取器 + 本地回环微服
│   └── cli.py                        # 命令行五步安全事务与健康体检
├── docs/                             # 统一存放个人数据（见 docs/README.md）
│   ├── backups/                      # 改前原件逐字节备份与 manifest.json
│   ├── logs/                         # 操作过程日志与本地回环服务输出日志
│   ├── audit/                        # 可读与结构化操作审计记录（latest.md / latest.json）
│   └── state/                        # 当前配置状态（config.json）
└── tests/
    └── test_antigravity_cn.py        # 单元测试与行为验证套件
```

## 开源协议

本项目基于 [MIT 协议](./LICENSE) 开源。
