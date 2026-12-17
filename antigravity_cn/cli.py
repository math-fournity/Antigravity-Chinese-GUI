"""CLI entrypoints for antigravity-cn (plan -> backup -> apply -> audit -> manual restart prompt)."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import signal
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import DEFAULT_HOST, DEFAULT_LOCALE, DEFAULT_PORT, SUPPORTED_LOCALES, __version__
from .audit_manager import (
    RunLogger,
    create_and_verify_backup,
    new_run_id,
    sha256_file,
    write_audit_artifacts,
)
from .config_manager import (
    MACOS_LABEL,
    PlatformPaths,
    check_health,
    check_login_shell_propagation,
    check_macos_tcc_warning,
    cleanup_legacy_home_artifacts,
    collect_backup_targets,
    detect_legacy_home_artifacts,
    detect_shell_rc_targets,
    discover_installation,
    install_linux_service,
    install_macos_launchagent,
    install_shell_env,
    install_windows_env_and_startup,
    load_config,
    pick_port,
    read_enable_i18n_flag,
    restore_from_backup,
    save_config,
    service_management_commands,
    snapshot_windows_hkcu_env,
    stop_persistent_service,
    uninstall_shell_env,
    update_app_storage,
    wait_for_health,
)
from .zip_ui import create_server


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat()


def _service_summary_dict(paths: PlatformPaths, port: int, running: bool = False, kind_override: Optional[str] = None) -> Dict[str, Any]:
    if paths.platform == "darwin":
        kind = kind_override or f"macOS LaunchAgent ({MACOS_LABEL}, RunAtLoad=true, KeepAlive=true)"
    elif paths.platform == "win32":
        kind = kind_override or "Windows Startup launcher (pythonw detached, HKCU\\Environment)"
    else:
        kind = kind_override or "Linux systemd --user service (enable --now)"
    return {
        "kind": kind,
        "why": "不修改任何官方二进制或 .app 签名，因此需本地轻量回环 HTTP 服务按需提供 devMode 引导与官方内置 6,957 条中文包",
        "persistent": True,
        "descriptor_path": str(paths.autostart_descriptor),
        "port": port,
        "url": f"http://{DEFAULT_HOST}:{port}",
        "running": running,
        "stdout_log": str(paths.server_out_log),
        "stderr_log": str(paths.server_err_log),
        "management_commands": service_management_commands(paths),
    }


def _repo_paths_summary(paths: PlatformPaths) -> Dict[str, str]:
    return {
        "仓库根目录": str(paths.repo_root),
        "修改前备份目录": str(paths.backups_dir),
        "操作与服务日志目录": str(paths.logs_dir),
        "审计报告目录": str(paths.audit_dir),
        "本地配置状态目录": str(paths.state_dir),
    }


def _require_confirmation(action_label: str, yes_flag: bool) -> bool:
    """Enforce Step 0 explicit confirmation gate before any filesystem/service mutation."""
    if yes_flag:
        return True
    if sys.stdin.isatty():
        try:
            ans = input(f"\n请确认是否继续执行 {action_label}？（先备份并验证，后写入配置并配置开机自启服务）[y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        return ans in ("y", "yes")
    print(
        f"[antigravity-cn] 安全拦截：未确认前拒绝直接改动系统（当前为非交互模式）。\n"
        f"请先运行 `python3 antigravity-cn.py plan` 向用户逐项汇报并等待确认；获得用户明确同意后再传 `--yes` 执行 {action_label}。",
        file=sys.stderr,
    )
    return False


def _build_plan_report(
    paths: PlatformPaths,
    locale: str,
    requested_port: int,
    ls_binary_arg: Optional[str],
    include_shell: bool,
    include_service: bool,
) -> Dict[str, Any]:
    inst = discover_installation(paths, explicit_path=ls_binary_arg)
    chosen_port = pick_port(requested_port)
    url = f"http://{DEFAULT_HOST}:{chosen_port}"
    shell_targets = [str(p) for p, _ in detect_shell_rc_targets(paths)] if (include_shell and paths.platform != "win32") else []
    backup_targets = collect_backup_targets(paths, include_shell=include_shell, include_service=include_service)
    legacy_items = [str(p) for p in detect_legacy_home_artifacts(paths)]
    tcc_warn = check_macos_tcc_warning(paths)

    external_mods: List[Dict[str, str]] = [
        {
            "target": str(paths.app_storage_path),
            "detail": '原子更新 JSON 键 jetski.developer.customFlagOverrides["enable-i18n"] = true（保留其余所有用户键）',
        }
    ]
    if include_shell:
        if paths.platform == "win32":
            external_mods.append({"target": "HKCU\\Environment", "detail": f"写入 AGY_DEV_UI_URL={url}, ANTIGRAVITY_LOCALE={locale}"})
        elif shell_targets:
            external_mods.append(
                {
                    "target": ", ".join(shell_targets),
                    "detail": f"写入受 ANTIGRAVITY_RESOLVING_ENVIRONMENT 隔离的条件环境变量 block（普通终端零注入）",
                }
            )
    if include_service:
        external_mods.append(
            {
                "target": str(paths.autostart_descriptor),
                "detail": f"注册开机自启动持久化本地回环服务 -> {url}（运行脚本位于仓库内，日志写至 {paths.logs_dir}）",
            }
        )

    ls_sha = sha256_file(inst.ls_binary) if (inst and inst.ls_binary.is_file()) else None
    return {
        "binary_modified": False,
        "binary_guarantee": "绝对不修改 Antigravity 任何可执行文件、.app 包或 app.asar（保留 Apple 公证与官方签名）",
        "discovered": bool(inst and inst.ui_meta),
        "probe_error": inst.probe_error if inst else "Antigravity installation not found",
        "ls_binary": str(inst.ls_binary) if inst else None,
        "ls_sha256": ls_sha,
        "app_bundle": str(inst.app_bundle) if (inst and inst.app_bundle) else None,
        "app_version": inst.app_version if inst else None,
        "locale": locale,
        "locale_supported": bool(inst and inst.ui_meta and locale in inst.ui_meta.locales),
        "bundled_locale_count": inst.ui_meta.locale_string_counts.get(locale) if (inst and inst.ui_meta) else None,
        "macos_tcc_warning": tcc_warn,
        "repo_paths": _repo_paths_summary(paths),
        "backup_targets": [str(t[2]) for t in backup_targets],
        "external_modifications": external_mods,
        "legacy_home_cleanup": legacy_items,
        "persistent_service": _service_summary_dict(paths, chosen_port, running=bool(check_health(DEFAULT_HOST, chosen_port)))
        if include_service
        else {"persistent": False, "skipped": True},
        "restart_policy": "完成后必须停下提示用户手动完全退出（Command+Q）并重开 Antigravity App；禁止 AI 自动杀进程或自重启。",
    }


def _print_plan_human(plan: Dict[str, Any]) -> None:
    print(f"[antigravity-cn v{__version__}] Step 0 执行前影响评估（只读预览，尚未修改任何文件）")
    print(f"• 二进制安全承诺 : {plan['binary_guarantee']}")
    if plan["discovered"]:
        print(f"• 目标客户端     : {plan['app_bundle'] or plan['ls_binary']} (v{plan['app_version'] or 'unknown'})")
        print(f"• 语言包校验     : {plan['locale']}（内置 {plan.get('bundled_locale_count')} 条官方文案，sha256={str(plan.get('ls_sha256') or '')[:12]}...）")
    else:
        print(f"• 客户端探测失败 : {plan.get('probe_error')}")
    if plan.get("macos_tcc_warning"):
        print(f"• ⚠️ 目录提醒     : {plan['macos_tcc_warning']}")

    print("\n1. 将预先完整备份到仓库内部的文件（先备份并校验 SHA-256 才修改）：")
    for b in plan["backup_targets"]:
        print(f"   - {b}")

    print("\n2. 将在仓库内 `docs/` 创建与保存的备份、日志、审计及状态目录（绝不放进用户家目录）：")
    for label, pval in plan["repo_paths"].items():
        print(f"   - {label}: {pval}")
    if plan["legacy_home_cleanup"]:
        print("\n   注：检测到旧版遗留在用户家目录的文件/目录，将在备份确认后自动清理：")
        for lpath in plan["legacy_home_cleanup"]:
            print(f"   - [待清理旧遗留] {lpath}")

    print("\n3. 将修改的外部最小系统接口（共以下几项）：")
    for item in plan["external_modifications"]:
        print(f"   - {item['target']}\n     说明: {item['detail']}")

    svc = plan["persistent_service"]
    if svc.get("persistent"):
        print("\n4. ⚠️ 持久化开机自启动服务告知（请确认已知晓）：")
        print(f"   - 服务类型 : {svc['kind']}")
        print(f"   - 监听地址 : {svc['url']}（严格仅本机回环，不对外网开放）")
        print(f"   - 为什么需要: {svc['why']}")
        print(f"   - 服务日志 : {svc['stdout_log']} / {svc['stderr_log']}")
        print(f"   - 启用期间请勿删除/移动仓库目录；随时可停用卸载：{svc['management_commands'][-1]}")

    print(f"\n5. 重启约定：{plan['restart_policy']}")


def cmd_plan(args: argparse.Namespace) -> int:
    paths = PlatformPaths.detect()
    plan = _build_plan_report(
        paths,
        locale=args.locale,
        requested_port=args.port,
        ls_binary_arg=args.ls_binary,
        include_shell=not args.no_shell,
        include_service=not args.no_service,
    )
    if args.json:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
    else:
        _print_plan_human(plan)
    return 0 if plan["discovered"] and plan["locale_supported"] else 2


def cmd_locales(args: argparse.Namespace) -> int:
    paths = PlatformPaths.detect()
    cfg = load_config(paths)
    ls_override = args.ls_binary or cfg.get("ls_binary")
    inst = discover_installation(paths, explicit_path=ls_override)
    if inst is None:
        print("Built-in supported locale codes:", ", ".join(SUPPORTED_LOCALES))
        return 0
    if inst.ui_meta is None:
        print(f"Found language_server at {inst.ls_binary} (version={inst.app_version or 'unknown'}),")
        print(f"but no bundled i18n packs were found: {inst.probe_error}")
        return 2
    print(f"Installed Antigravity language_server: {inst.ls_binary} (version={inst.app_version or 'unknown'})")
    print(f"Embedded UI entries: {inst.ui_meta.entry_count}")
    for loc in inst.ui_meta.locales:
        cnt = inst.ui_meta.locale_string_counts.get(loc, 0)
        mark = " (default)" if loc == DEFAULT_LOCALE else ""
        print(f"  - {loc:<8} : {cnt} messages{mark}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    paths = PlatformPaths.detect()
    cfg = load_config(paths)
    ls_override = args.ls_binary or os.environ.get("AGY_CN_LS_PATH") or cfg.get("ls_binary")
    locale = args.locale or cfg.get("locale") or DEFAULT_LOCALE
    port = args.port or int(cfg.get("port") or DEFAULT_PORT)

    inst = discover_installation(paths, explicit_path=ls_override)
    if inst is None or inst.ui_meta is None:
        msg = inst.probe_error if inst else "Antigravity installation not found"
        print(f"[antigravity-cn] ERROR: {msg}", file=sys.stderr)
        return 2

    srv, store = create_server(inst.ls_binary, locale=locale, host=DEFAULT_HOST, port=port, quiet=args.quiet)
    actual_port = srv.server_address[1]
    if not args.quiet:
        print(
            f"[antigravity-cn] Serving UI from {inst.ls_binary} "
            f"({len(store.metadata.locales) if store.metadata else 0} locales, active={locale}) "
            f"at http://{DEFAULT_HOST}:{actual_port}/"
        )

    def _stop(_sig, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    paths = PlatformPaths.detect()
    locale = args.locale
    inst = discover_installation(paths, explicit_path=args.ls_binary)
    if inst is None:
        print("[antigravity-cn] 未检测到 Antigravity 客户端，请使用 `--ls-binary /path/to/language_server` 指定路径。", file=sys.stderr)
        return 2
    if inst.ui_meta is None:
        ver = inst.app_version or "unknown"
        print(f"[antigravity-cn] 检测到已安装的 Antigravity：{inst.ls_binary} (版本 {ver})", file=sys.stderr)
        print(f"[antigravity-cn] 该版本未内置官方 i18n/*.json 语言包：{inst.probe_error}", file=sys.stderr)
        print("[antigravity-cn] 请先将 Antigravity 更新至 v2.41.1+（官方已内嵌 6,957 条 zh-CN 文案）后重试。", file=sys.stderr)
        return 2
    if locale not in inst.ui_meta.locales:
        print(f"[antigravity-cn] 语言 {locale!r} 不在官方内置语言包中，可选值: {', '.join(inst.ui_meta.locales)}", file=sys.stderr)
        return 2

    plan = _build_plan_report(
        paths,
        locale=locale,
        requested_port=args.port,
        ls_binary_arg=args.ls_binary,
        include_shell=not args.no_shell,
        include_service=not args.no_service,
    )
    if not args.yes:
        _print_plan_human(plan)
        if not _require_confirmation("install", yes_flag=False):
            return 4

    port = int(plan["persistent_service"].get("port") or pick_port(args.port or DEFAULT_PORT))
    url = f"http://{DEFAULT_HOST}:{port}"
    run_id = new_run_id("install")
    logger = RunLogger(paths.logs_dir / f"{run_id}.log")
    logger.log("START", f"Begin antigravity-cn v{__version__} install (locale={locale}, url={url}, binary_modified=False)")

    # Step 1: Mandatory pre-change backup + SHA-256 verification before mutating anything
    try:
        targets = collect_backup_targets(paths, include_shell=not args.no_shell, include_service=not args.no_service)
        extra_snaps: Dict[str, Any] = {}
        win_env = snapshot_windows_hkcu_env()
        if win_env is not None:
            extra_snaps["windows/hkcu_environment.json"] = win_env
        backup_root, backup_items, manifest_path = create_and_verify_backup(
            paths.backups_dir,
            run_id=run_id,
            targets=targets,
            extra_json_snapshots=extra_snaps or None,
            logger=logger,
        )
    except Exception as exc:
        logger.log("ERROR", f"Backup stage aborted install: {exc}")
        print(f"[antigravity-cn] 备份阶段失败，未修改任何系统文件：{exc}", file=sys.stderr)
        return 5

    changes: List[Dict[str, str]] = []
    # Optional cleanup of v1.0.0 home clutter AFTER verified backup
    cleaned_legacy = cleanup_legacy_home_artifacts(paths, logger=logger)
    for lp in cleaned_legacy:
        changes.append({"target": str(lp), "action": "migrated_and_cleaned", "detail": "已备份留存进 repo docs/backups 后清除旧版家目录遗留"})

    # Step 2: Atomic config & repo-local state writes
    update_app_storage(paths.app_storage_path, enable=True)
    logger.log("APPLY", f"Updated {paths.app_storage_path} (enable-i18n=true)")
    changes.append({"target": str(paths.app_storage_path), "action": "updated", "detail": '设置 jetski.developer.customFlagOverrides["enable-i18n"] = true'})

    save_config(
        paths,
        {
            "locale": locale,
            "port": port,
            "url": url,
            "ls_binary": str(inst.ls_binary),
            "app_version": inst.app_version,
            "last_backup_dir": str(backup_root),
            "last_run_id": run_id,
        },
    )
    logger.log("APPLY", f"Saved state config inside repo: {paths.config_file}")
    changes.append({"target": str(paths.config_file), "action": "written", "detail": f"写入状态配置 (locale={locale}, port={port})"})

    rc_files: List[Path] = []
    if not args.no_shell:
        rc_files = install_shell_env(paths, url=url, locale=locale)
        for rc in rc_files:
            logger.log("APPLY", f"Updated guarded shell env block in {rc}")
            changes.append({"target": str(rc), "action": "updated", "detail": f"写入受 ANTIGRAVITY_RESOLVING_ENVIRONMENT 隔离的条件环境变量 ({url}, {locale})"})

    # Step 3: Persistent background UI loopback daemon (pointing straight to repo entrypoint & docs/logs/)
    service_info = "skipped (--no-service)"
    svc_running = False
    if not args.no_service:
        if paths.platform == "darwin":
            plist = install_macos_launchagent(paths, sys.executable, paths.repo_entrypoint, inst.ls_binary, locale, port)
            service_info = f"LaunchAgent:{plist}"
            changes.append({"target": str(plist), "action": "installed_persistent", "detail": f"注册 macOS 开机/登录自启动持久化 LaunchAgent ({MACOS_LABEL}) -> {url}"})
        elif paths.platform == "win32":
            service_info, desc_p = install_windows_env_and_startup(paths, sys.executable, paths.repo_entrypoint, inst.ls_binary, locale, port, url)
            changes.append({"target": str(desc_p), "action": "installed_persistent", "detail": f"配置 HKCU\\Environment 与 Windows 开机自启脚本 -> {url}"})
        else:
            service_info, desc_p = install_linux_service(paths, sys.executable, paths.repo_entrypoint, inst.ls_binary, locale, port)
            changes.append({"target": str(desc_p), "action": "installed_persistent", "detail": f"配置 Linux 用户级持久化自启服务 -> {url}"})

        health = wait_for_health(DEFAULT_HOST, port, timeout_s=12.0)
        if not health:
            logger.log("ERROR", f"Persistent loopback daemon failed health check within 12s (see {paths.server_err_log})")
            print(f"[antigravity-cn] 警告：持久化后台服务未在 12s 内就绪，请检查日志 {paths.server_err_log}", file=sys.stderr)
            if plan.get("macos_tcc_warning"):
                print(f"[antigravity-cn] 排查提示：{plan['macos_tcc_warning']}", file=sys.stderr)
            return 3
        svc_running = True
        logger.log("VERIFY", f"Persistent loopback daemon ready at {url} ({service_info})")

    # Step 4: Write full auditable records strictly inside repo docs/audit/
    audit_payload: Dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "action": "install",
        "timestamp": _now_iso(),
        "repo_root": str(paths.repo_root),
        "log_path": str(logger.log_path),
        "binary_modified": False,
        "ls_binary": str(inst.ls_binary),
        "ls_sha256": plan.get("ls_sha256"),
        "app_version": inst.app_version,
        "locale": locale,
        "service_url": url,
        "backup_dir": str(backup_root),
        "backup_manifest": str(manifest_path),
        "backup_items": [vars(it) for it in backup_items],
        "changes": changes,
        "service": _service_summary_dict(paths, port, running=svc_running) if not args.no_service else {"kind": "skipped", "persistent": False, "running": False, "stdout_log": str(paths.server_out_log), "stderr_log": str(paths.server_err_log)},
        "repo_paths": _repo_paths_summary(paths),
    }
    _md_p, _json_p, latest_md, _latest_json = write_audit_artifacts(paths.audit_dir, run_id, audit_payload, logger=logger)

    cnt = inst.ui_meta.locale_string_counts.get(locale, 0)
    print(f"[antigravity-cn v{__version__}] 安装与审计落盘完成（零改客户端二进制 / 保留官方签名）：")
    print(f"  • 目标客户端  : {inst.app_bundle or inst.ls_binary} (v{inst.app_version or 'unknown'})")
    print(f"  • 启用语言包  : {locale}（官方内置 {cnt} 条）")
    print(f"  • 改前备份目录: {backup_root}（已通过 SHA-256 校验）")
    print(f"  • 操作日志路径: {logger.log_path}")
    print(f"  • 可审计记录  : {latest_md}")
    if not args.no_service:
        print(f"  • 持久化服务  : {url}（{service_info}；开机/登录自启，服务日志位于 {paths.logs_dir}）")
    print("\n🛑 最后一步（必须由您手动完成，脚本与 AI 均不会自动关闭 App）：")
    print("   请手动完全退出 Antigravity App（macOS 按 Command+Q；Windows/Linux 退出主程序与托盘），然后重新打开即可使用官方中文界面。")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    paths = PlatformPaths.detect()
    if not _require_confirmation("uninstall", yes_flag=args.yes):
        return 4

    run_id = new_run_id("uninstall")
    logger = RunLogger(paths.logs_dir / f"{run_id}.log")
    logger.log("START", f"Begin uninstall (purge_docs={args.purge_docs})")

    # Backup before uninstall mutations too so everything stays auditable
    backup_root: Optional[Path] = None
    manifest_path: Optional[Path] = None
    backup_items: List[Any] = []
    try:
        targets = collect_backup_targets(paths, include_shell=True, include_service=True)
        backup_root, backup_items, manifest_path = create_and_verify_backup(
            paths.backups_dir, run_id=run_id, targets=targets, logger=logger
        )
    except Exception as exc:
        logger.log("WARN", f"Pre-uninstall backup warning: {exc}")

    update_app_storage(paths.app_storage_path, enable=False)
    cleaned_rc = uninstall_shell_env(paths)
    stopped = stop_persistent_service(paths)
    cleaned_legacy = cleanup_legacy_home_artifacts(paths, logger=logger)
    if paths.config_file.is_file():
        paths.config_file.unlink()

    changes: List[Dict[str, str]] = [
        {"target": str(paths.app_storage_path), "action": "cleaned", "detail": "移除 enable-i18n 覆写（保留其余配置）"},
    ]
    for rc in cleaned_rc:
        changes.append({"target": str(rc), "action": "cleaned", "detail": "移除 antigravity-cn 环境变量条件块"})
    changes.append({"target": str(paths.autostart_descriptor), "action": "stopped_and_removed" if stopped else "not_present", "detail": "停用并删除开机自启持久化服务"})
    for lp in cleaned_legacy:
        changes.append({"target": str(lp), "action": "cleaned_legacy", "detail": "清理旧版家目录遗留"})

    if args.purge_docs:
        for d in (paths.backups_dir, paths.logs_dir, paths.audit_dir, paths.state_dir):
            if d.is_dir():
                for child in d.iterdir():
                    if child.name == ".gitkeep":
                        continue
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
        print("[antigravity-cn] 已卸载并清除仓库 docs/ 下的个人备份、日志与状态数据（保留 .gitkeep 与 docs/README.md）。")
        return 0

    audit_payload = {
        "schema_version": 1,
        "run_id": run_id,
        "action": "uninstall",
        "timestamp": _now_iso(),
        "repo_root": str(paths.repo_root),
        "log_path": str(logger.log_path),
        "binary_modified": False,
        "backup_dir": str(backup_root) if backup_root else "",
        "backup_manifest": str(manifest_path) if manifest_path else "",
        "backup_items": [vars(it) for it in backup_items],
        "changes": changes,
        "service": {"kind": "uninstalled", "persistent": False, "descriptor_path": str(paths.autostart_descriptor), "url": "", "running": False, "stdout_log": str(paths.server_out_log), "stderr_log": str(paths.server_err_log)},
        "repo_paths": _repo_paths_summary(paths),
    }
    _m, _j, latest_md, _lj = write_audit_artifacts(paths.audit_dir, run_id, audit_payload, logger=logger)
    print("[antigravity-cn] 已卸载并恢复原始英文配置：")
    print(f"  • 清理 app_storage : {paths.app_storage_path}")
    print(f"  • 清理 Shell 注入  : {', '.join(str(x) for x in cleaned_rc) or '无'}")
    print(f"  • 停用后台服务     : {'已停止并移除' if stopped else '未注册'}")
    print(f"  • 审计记录已保存   : {latest_md}")
    print("\n🛑 请手动完全退出并重新打开 Antigravity App 后即恢复原生英文默认行为。")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    paths = PlatformPaths.detect()
    if not _require_confirmation("restore", yes_flag=args.yes):
        return 4

    run_id = new_run_id("restore")
    logger = RunLogger(paths.logs_dir / f"{run_id}.log")
    logger.log("START", f"Begin restore from backup selector={args.backup!r}")
    try:
        manifest_path, restored_actions = restore_from_backup(paths, selector=args.backup, logger=logger)
    except Exception as exc:
        logger.log("ERROR", f"Restore failed: {exc}")
        print(f"[antigravity-cn] 还原失败：{exc}", file=sys.stderr)
        return 2

    audit_payload = {
        "schema_version": 1,
        "run_id": run_id,
        "action": "restore",
        "timestamp": _now_iso(),
        "repo_root": str(paths.repo_root),
        "log_path": str(logger.log_path),
        "binary_modified": False,
        "backup_dir": str(manifest_path.parent),
        "backup_manifest": str(manifest_path),
        "backup_items": [],
        "changes": restored_actions,
        "service": {"kind": "stopped_and_removed", "persistent": False, "descriptor_path": str(paths.autostart_descriptor), "url": "", "running": False, "stdout_log": str(paths.server_out_log), "stderr_log": str(paths.server_err_log)},
        "repo_paths": _repo_paths_summary(paths),
    }
    _m, _j, latest_md, _lj = write_audit_artifacts(paths.audit_dir, run_id, audit_payload, logger=logger)
    print("[antigravity-cn] 已按改前快照精确还原全部受影响文件并停用自启服务：")
    for act in restored_actions:
        print(f"  • {act['target']} ({act['action']})")
    print(f"  • 审计记录: {latest_md}")
    print("\n🛑 请手动完全退出并重新打开 Antigravity App。")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    paths = PlatformPaths.detect()
    cfg = load_config(paths)
    ls_override = args.ls_binary or cfg.get("ls_binary")
    inst = discover_installation(paths, explicit_path=ls_override)
    port = int(cfg.get("port") or DEFAULT_PORT)
    locale = cfg.get("locale") or DEFAULT_LOCALE
    health = check_health(DEFAULT_HOST, port)
    flag = read_enable_i18n_flag(paths.app_storage_path)
    shell_ok, shell_detail = (
        check_login_shell_propagation(cfg.get("url") or f"http://{DEFAULT_HOST}:{port}", locale)
        if paths.platform != "win32"
        else (True, "Windows HKCU/User env mode")
    )

    latest_audit = paths.audit_dir / "latest.md"
    report = {
        "configured": bool(cfg),
        "binary_modified": False,
        "locale": locale,
        "port": port,
        "ls_binary": str(inst.ls_binary) if inst else None,
        "app_version": inst.app_version if inst else None,
        "bundled_zh_cn_count": inst.ui_meta.locale_string_counts.get("zh-CN") if (inst and inst.ui_meta) else None,
        "app_storage_enable_i18n": flag,
        "server_running": bool(health and health.get("ok")),
        "autostart_registered": paths.autostart_descriptor.is_file(),
        "autostart_descriptor": str(paths.autostart_descriptor),
        "shell_propagation_ok": shell_ok,
        "shell_detail": shell_detail,
        "latest_audit_md": str(latest_audit) if latest_audit.is_file() else None,
        "legacy_home_artifacts": [str(p) for p in detect_legacy_home_artifacts(paths)],
    }
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for k, v in report.items():
            print(f"{k}: {v}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    paths = PlatformPaths.detect()
    cfg = load_config(paths)
    port = int(cfg.get("port") or DEFAULT_PORT)
    locale = cfg.get("locale") or DEFAULT_LOCALE
    expected_url = cfg.get("url") or f"http://{DEFAULT_HOST}:{port}"
    ls_override = args.ls_binary or cfg.get("ls_binary")
    inst = discover_installation(paths, explicit_path=ls_override)

    failures: List[str] = []
    if not inst or not inst.ui_meta:
        failures.append(f"language_server check failed: {inst.probe_error if inst else 'not found'}")
    else:
        print(f"[PASS] language_server ({inst.app_version or 'unknown'}, binary_modified=False): {inst.ls_binary}, zh-CN={inst.ui_meta.locale_string_counts.get('zh-CN')} entries")

    flag = read_enable_i18n_flag(paths.app_storage_path)
    if flag is True:
        print(f"[PASS] app_storage.json enable-i18n=true: {paths.app_storage_path}")
    else:
        failures.append(f"app_storage.json enable-i18n={flag!r} ({paths.app_storage_path})")

    if paths.platform != "win32":
        ok, detail = check_login_shell_propagation(expected_url, locale)
        if ok:
            print(f"[PASS] loginShellEnv propagation: {detail}")
        else:
            failures.append(f"loginShellEnv check failed: {detail}")

    health = check_health(DEFAULT_HOST, port)
    if health and health.get("ok"):
        try:
            with urllib.request.urlopen(f"http://{DEFAULT_HOST}:{port}/", timeout=1.5) as r1:
                html = r1.read().decode("utf-8", "replace")
            with urllib.request.urlopen(f"http://{DEFAULT_HOST}:{port}/i18n/{locale}.json", timeout=1.5) as r2:
                i18n = json.loads(r2.read().decode("utf-8"))
            if 'id="antigravity-cn-boot"' in html and isinstance(i18n, dict) and len(i18n) > 1000:
                print(f"[PASS] ZipUiServer loopback ({expected_url}): index patched & i18n/{locale}.json ({len(i18n)} entries)")
            else:
                failures.append("ZipUiServer response malformed")
        except Exception as exc:
            failures.append(f"ZipUiServer HTTP check failed: {exc}")
    else:
        failures.append(f"ZipUiServer not responding at http://{DEFAULT_HOST}:{port}")

    latest_audit = paths.audit_dir / "latest.md"
    legacy_items = detect_legacy_home_artifacts(paths)
    if latest_audit.is_file() and paths.autostart_descriptor.is_file() and not legacy_items:
        print(f"[PASS] Persistent service & repo docs audit ready: {latest_audit}")
    else:
        if not paths.autostart_descriptor.is_file():
            failures.append(f"Persistent autostart descriptor missing: {paths.autostart_descriptor}")
        if not latest_audit.is_file():
            failures.append(f"Repo audit record missing: {latest_audit}")
        if legacy_items:
            failures.append(f"Legacy home artifacts still exist (run install --yes to migrate/clean): {[str(x) for x in legacy_items]}")

    if failures:
        for fmsg in failures:
            print(f"[FAIL] {fmsg}", file=sys.stderr)
        return 1
    print("[OK] All antigravity-cn self-checks passed.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="antigravity-cn",
        description="Zero-binary-edit official Chinese language pack enabler for Antigravity Desktop (v2.41.1+).",
    )
    parser.add_argument("--version", action="version", version=f"antigravity-cn {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="Step 0: Read-only preview of all changes, backups, logs, and persistent service details")
    p_plan.add_argument("--locale", default=DEFAULT_LOCALE, help="Target bundled locale (default: zh-CN)")
    p_plan.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Loopback bridge port (default: {DEFAULT_PORT})")
    p_plan.add_argument("--ls-binary", help="Explicit path to Antigravity language_server binary or .app")
    p_plan.add_argument("--no-shell", action="store_true", help="Do not modify shell startup files")
    p_plan.add_argument("--no-service", action="store_true", help="Do not install/start background loopback service")
    p_plan.add_argument("--json", action="store_true", help="Emit JSON output")
    p_plan.set_defaults(func=cmd_plan)

    p_inst = sub.add_parser("install", help="Step 1-3: Backup -> Configure -> Start persistent service -> Audit")
    p_inst.add_argument("--locale", default=DEFAULT_LOCALE, help="Target bundled locale (default: zh-CN)")
    p_inst.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Loopback bridge port (default: {DEFAULT_PORT})")
    p_inst.add_argument("--ls-binary", help="Explicit path to Antigravity language_server binary or .app")
    p_inst.add_argument("--no-shell", action="store_true", help="Do not modify shell startup files")
    p_inst.add_argument("--no-service", action="store_true", help="Do not install/start background loopback service")
    p_inst.add_argument("-y", "--yes", "--no-confirm", dest="yes", action="store_true", help="Confirm pre-checked changes (use only after reporting `plan` to user)")
    p_inst.set_defaults(func=cmd_install)

    p_un = sub.add_parser("uninstall", help="Remove antigravity-cn configuration and stop persistent service")
    p_un.add_argument("--purge", "--purge-docs", dest="purge_docs", action="store_true", help="Also clear personal files under repo docs/{backups,logs,audit,state}")
    p_un.add_argument("-y", "--yes", dest="yes", action="store_true", help="Confirm uninstall without interactive prompt")
    p_un.set_defaults(func=cmd_uninstall)

    p_res = sub.add_parser("restore", help="Restore pre-change files byte-for-byte from docs/backups/<run-id>/")
    p_res.add_argument("--backup", default="latest", help="Backup run ID under docs/backups/ or 'latest'")
    p_res.add_argument("-y", "--yes", dest="yes", action="store_true", help="Confirm restore without interactive prompt")
    p_res.set_defaults(func=cmd_restore)

    p_srv = sub.add_parser("serve", help="Run the loopback ZIP UI server in the foreground")
    p_srv.add_argument("--locale", help="Target bundled locale (default: from docs/state/config.json or zh-CN)")
    p_srv.add_argument("--port", type=int, help=f"Port to listen on (default: from config or {DEFAULT_PORT})")
    p_srv.add_argument("--ls-binary", help="Explicit path to Antigravity language_server binary or .app")
    p_srv.add_argument("--quiet", action="store_true", help="Suppress per-request HTTP logs")
    p_srv.set_defaults(func=cmd_serve)

    p_loc = sub.add_parser("locales", help="List bundled official locales inside installed language_server")
    p_loc.add_argument("--ls-binary", help="Explicit path to Antigravity language_server binary or .app")
    p_loc.set_defaults(func=cmd_locales)

    p_st = sub.add_parser("status", help="Show current installation, audit & service status")
    p_st.add_argument("--ls-binary", help="Explicit path to Antigravity language_server binary or .app")
    p_st.add_argument("--json", action="store_true", help="Emit JSON output")
    p_st.set_defaults(func=cmd_status)

    p_doc = sub.add_parser("doctor", help="Run 5-pillar end-to-end health checks on configured environment")
    p_doc.add_argument("--ls-binary", help="Explicit path to Antigravity language_server binary or .app")
    p_doc.set_defaults(func=cmd_doctor)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))
