# `docs/` —— 备份、修改日志、审计记录与本地服务状态目录

本仓库严格遵守 **「不向用户家目录散落私有备份与修改日志」** 原则：所有由脚本或 AI 产生的过程记录均统一存放在本目录对应子目录下（`.gitignore` 已自动屏蔽个人数据文件，不会意外提交进 Git 仓库）。

| 子目录 | 存放内容 | AI 排查 / 用户自查用途 |
|---|---|---|
| `docs/backups/<run-id>/` | 每次修改前自动备份的原始文件副本及 `manifest.json`（含原路径、存在性、字节大小与 SHA-256 校验值） | 出问题时用于核对修改前原状或执行 `python3 antigravity-cn.py restore` 精确还原 |
| `docs/logs/` | 每次安装/卸载/还原的详细操作日志（`<run-id>.log`），以及本地回环守护服务的标准输出与错误日志（`server.out.log` / `server.err.log`） | 排查配置写入过程与守护服务报错 |
| `docs/audit/` | 每次执行结束自动写入的可审计档案（`<run-id>.md` / `<run-id>.json` 以及始终指向最新一次操作的 `latest.md` / `latest.json`） | 方便用户及后续接入的 AI 直接审计到底改了什么、备份了什么、相关文件与持久化服务都在哪里 |
| `docs/state/` | 本仓库配置运行状态（`config.json`、`server.pid` 等） | 供 `status`、`doctor` 与开机自启服务读取当前配置 |
