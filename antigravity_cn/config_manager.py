"""Cross-platform discovery, repo-local docs paths, config persistence, backup/restore, and service lifecycle."""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import DEFAULT_HOST, DEFAULT_LOCALE, DEFAULT_PORT, __version__
from .audit_manager import (
    BackupItem,
    RunLogger,
    atomic_write_bytes,
    atomic_write_text,
    resolve_backup_manifest,
    sha256_file,
    verify_backup_manifest,
)
from .zip_ui import EmbeddedUiMetadata, load_embedded_ui_zip

MARKER_BEGIN = "# >>> antigravity-cn >>>"
MARKER_END = "# <<< antigravity-cn <<<"
MACOS_LABEL = "io.antigravity.cn"
LINUX_SERVICE_NAME = "antigravity-cn.service"
CUSTOM_FLAG_KEY = "jetski.developer.customFlagOverrides"


def default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


@dataclasses.dataclass
class PlatformPaths:
    platform: str
    home: Path
    repo_root: Path
    user_data_dir: Path
    docs_dir: Path
    backups_dir: Path
    logs_dir: Path
    audit_dir: Path
    state_dir: Path
    config_file: Path
    pid_file: Path
    server_out_log: Path
    server_err_log: Path
    app_storage_path: Path

    @classmethod
    def detect(
        cls,
        home_dir: Optional[Path] = None,
        platform_name: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        repo_root: Optional[Path] = None,
    ) -> "PlatformPaths":
        env_map = env if env is not None else dict(os.environ)
        plat = platform_name or sys.platform
        home = (home_dir or Path.home()).expanduser().resolve()
        repo_override = env_map.get("ANTIGRAVITY_CN_REPO_ROOT")
        repo = (repo_root or (Path(repo_override) if repo_override else default_repo_root())).expanduser().resolve()
        if plat == "darwin":
            user_data = home / "Library" / "Application Support" / "Antigravity"
        elif plat == "win32":
            appdata = env_map.get("APPDATA")
            user_data = (Path(appdata) if appdata else home / "AppData" / "Roaming") / "Antigravity"
        else:
            xdg = env_map.get("XDG_CONFIG_HOME")
            xdg_path = Path(xdg) if xdg else home / ".config"
            user_data = xdg_path / "Antigravity"

        docs_dir = repo / "docs"
        backups_dir = docs_dir / "backups"
        logs_dir = docs_dir / "logs"
        audit_dir = docs_dir / "audit"
        state_dir = docs_dir / "state"
        return cls(
            platform=plat,
            home=home,
            repo_root=repo,
            user_data_dir=user_data,
            docs_dir=docs_dir,
            backups_dir=backups_dir,
            logs_dir=logs_dir,
            audit_dir=audit_dir,
            state_dir=state_dir,
            config_file=state_dir / "config.json",
            pid_file=state_dir / "server.pid",
            server_out_log=logs_dir / "server.out.log",
            server_err_log=logs_dir / "server.err.log",
            app_storage_path=user_data / "app_storage.json",
        )

    @property
    def repo_entrypoint(self) -> Path:
        return self.repo_root / "antigravity-cn.py"

    @property
    def autostart_descriptor(self) -> Path:
        if self.platform == "darwin":
            return self.home / "Library" / "LaunchAgents" / f"{MACOS_LABEL}.plist"
        if self.platform == "win32":
            return self.user_data_dir.parent / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "antigravity-cn.vbs"
        return self.home / ".config" / "systemd" / "user" / LINUX_SERVICE_NAME

    @property
    def legacy_home_config_dir(self) -> Path:
        if self.platform == "win32":
            return self.user_data_dir.parent.parent / "Local" / "antigravity-cn"
        return self.home / ".config" / "antigravity-cn"

    @property
    def legacy_app_storage_bak(self) -> Path:
        return self.app_storage_path.with_name(f"{self.app_storage_path.name}.antigravity-cn.bak")


@dataclasses.dataclass
class DiscoveredInstallation:
    ls_binary: Path
    app_bundle: Optional[Path]
    app_version: Optional[str]
    ui_meta: Optional[EmbeddedUiMetadata]
    probe_error: Optional[str] = None


def check_macos_tcc_warning(paths: PlatformPaths) -> Optional[str]:
    """Warn if repo_root resides in a macOS TCC-protected user folder that may block launchd background access."""
    if paths.platform != "darwin":
        return None
    repo_res = paths.repo_root.resolve()
    for folder_name in ("Downloads", "Desktop", "Documents"):
        protected = (paths.home / folder_name).resolve()
        try:
            repo_res.relative_to(protected)
            return (
                f"警告：当前仓库位于受 macOS 隐私权限 (TCC) 保护的目录 `{protected}` 内（`{repo_res}`）。"
                f"由 `launchd` 后台开机自启动拉起的 `python3` 可能无法直接读写该目录，建议先将仓库移动到非隐私目录（例如 `~/antigravity-cn`）后再执行安装。"
            )
        except ValueError:
            continue
    return None


def candidate_ls_binaries(
    platform_name: str,
    home: Path,
    explicit_path: Optional[str | Path] = None,
    env: Optional[Dict[str, str]] = None,
) -> List[Path]:
    env_map = env if env is not None else dict(os.environ)
    candidates: List[Path] = []
    if explicit_path:
        ep = Path(explicit_path).expanduser()
        if ep.is_dir():
            for sub in (
                Path("Contents/Resources/bin/language_server"),
                Path("resources/bin/language_server"),
                Path("resources/bin/language_server.exe"),
                Path("bin/language_server"),
                Path("bin/language_server.exe"),
            ):
                if (ep / sub).exists():
                    candidates.append(ep / sub)
        else:
            candidates.append(ep)
        return candidates

    if platform_name == "darwin":
        for root in (Path("/Applications"), home / "Applications"):
            candidates.append(root / "Antigravity.app" / "Contents" / "Resources" / "bin" / "language_server")
    elif platform_name == "win32":
        local_app = Path(env_map.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        prog_files = Path(env_map.get("ProgramFiles") or "C:/Program Files")
        for base in (local_app / "Programs" / "Antigravity", local_app / "Antigravity", prog_files / "Antigravity"):
            candidates.append(base / "resources" / "bin" / "language_server.exe")
    else:
        for base in (
            Path("/opt/Antigravity"),
            Path("/usr/lib/antigravity"),
            Path("/usr/share/antigravity"),
            home / ".local" / "share" / "Antigravity",
            home / ".local" / "share" / "antigravity",
        ):
            candidates.append(base / "resources" / "bin" / "language_server")

    seen = set()
    unique: List[Path] = []
    for c in candidates:
        if str(c) not in seen:
            seen.add(str(c))
            unique.append(c)
    return unique


def _read_macos_app_version(ls_binary: Path) -> Tuple[Optional[Path], Optional[str]]:
    parts = ls_binary.parts
    for i in range(len(parts) - 1, -1, -1):
        if parts[i].endswith(".app"):
            app_dir = Path(*parts[: i + 1])
            info_plist = app_dir / "Contents" / "Info.plist"
            if info_plist.is_file():
                try:
                    with info_plist.open("rb") as f:
                        plist = plistlib.load(f)
                    ver = plist.get("CFBundleShortVersionString") or plist.get("CFBundleVersion")
                    return app_dir, str(ver) if ver else None
                except Exception:
                    return app_dir, None
            return app_dir, None
    return None, None


def discover_installation(
    paths: PlatformPaths,
    explicit_path: Optional[str | Path] = None,
    env: Optional[Dict[str, str]] = None,
) -> Optional[DiscoveredInstallation]:
    existing: List[Path] = []
    for cand in candidate_ls_binaries(paths.platform, paths.home, explicit_path=explicit_path, env=env):
        if cand.is_file():
            existing.append(cand)
    if not existing:
        return None

    fallback: Optional[DiscoveredInstallation] = None
    for ls_bin in existing:
        app_bundle, app_ver = _read_macos_app_version(ls_bin) if paths.platform == "darwin" else (None, None)
        try:
            zf, meta = load_embedded_ui_zip(ls_bin)
            zf.close()
            return DiscoveredInstallation(
                ls_binary=ls_bin,
                app_bundle=app_bundle,
                app_version=app_ver,
                ui_meta=meta,
                probe_error=None,
            )
        except Exception as exc:
            if fallback is None:
                fallback = DiscoveredInstallation(
                    ls_binary=ls_bin,
                    app_bundle=app_bundle,
                    app_version=app_ver,
                    ui_meta=None,
                    probe_error=str(exc),
                )
    return fallback


def update_app_storage(app_storage_path: Path, enable: bool = True) -> Dict[str, Any]:
    """Atomically set/unset ``enable-i18n`` inside ``app_storage.json``. Never writes ``.bak`` in home."""
    existing: Dict[str, Any] = {}
    if app_storage_path.is_file():
        raw = app_storage_path.read_text(encoding="utf-8").strip()
        if raw:
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError(f"{app_storage_path} is not a JSON object")
            existing = parsed

    overrides: Dict[str, Any] = {}
    cur_val = existing.get(CUSTOM_FLAG_KEY)
    if isinstance(cur_val, str) and cur_val.strip():
        try:
            loaded = json.loads(cur_val)
            if isinstance(loaded, dict):
                overrides = loaded
        except Exception:
            overrides = {}
    elif isinstance(cur_val, dict):
        overrides = dict(cur_val)

    if enable:
        overrides["enable-i18n"] = True
        existing[CUSTOM_FLAG_KEY] = json.dumps(overrides, ensure_ascii=False)
    else:
        if "enable-i18n" in overrides:
            del overrides["enable-i18n"]
        if overrides:
            existing[CUSTOM_FLAG_KEY] = json.dumps(overrides, ensure_ascii=False)
        else:
            existing.pop(CUSTOM_FLAG_KEY, None)

    atomic_write_text(app_storage_path, json.dumps(existing, indent=2, ensure_ascii=False) + "\n")
    return existing


def read_enable_i18n_flag(app_storage_path: Path) -> Optional[bool]:
    if not app_storage_path.is_file():
        return None
    try:
        data = json.loads(app_storage_path.read_text(encoding="utf-8"))
        raw = data.get(CUSTOM_FLAG_KEY)
        if isinstance(raw, str):
            raw = json.loads(raw)
        if isinstance(raw, dict) and "enable-i18n" in raw:
            val = raw["enable-i18n"]
            return val if isinstance(val, bool) else None
    except Exception:
        return None
    return None


def _strip_marker_block(text: str) -> str:
    lines = text.splitlines(keepends=True)
    out: List[str] = []
    inside = False
    for ln in lines:
        s = ln.strip()
        if s == MARKER_BEGIN:
            inside = True
            continue
        if inside and s == MARKER_END:
            inside = False
            continue
        if not inside:
            out.append(ln)
    cleaned = "".join(out).rstrip()
    return (cleaned + "\n") if cleaned else ""


def render_posix_env_block(url: str, locale: str) -> str:
    return (
        f"{MARKER_BEGIN}\n"
        'if [ -n "${ANTIGRAVITY_RESOLVING_ENVIRONMENT:-}" ]; then\n'
        f'  export AGY_DEV_UI_URL="{url}"\n'
        f'  export ANTIGRAVITY_LOCALE="{locale}"\n'
        "fi\n"
        f"{MARKER_END}\n"
    )


def render_fish_env_block(url: str, locale: str) -> str:
    return (
        f"{MARKER_BEGIN}\n"
        "if set -q ANTIGRAVITY_RESOLVING_ENVIRONMENT\n"
        f'  set -gx AGY_DEV_UI_URL "{url}"\n'
        f'  set -gx ANTIGRAVITY_LOCALE "{locale}"\n'
        "end\n"
        f"{MARKER_END}\n"
    )


def detect_shell_rc_targets(paths: PlatformPaths, shell_path: Optional[str] = None) -> List[Tuple[Path, str]]:
    """Return list of (rc_file, kind) to update on POSIX without touching unrelated shells."""
    sh = Path(shell_path or os.environ.get("SHELL", "")).name
    targets: List[Tuple[Path, str]] = []
    if paths.platform == "win32":
        return targets

    if sh == "zsh" or paths.platform == "darwin":
        targets.append((paths.home / ".zshenv", "posix"))
    if sh == "bash" or (paths.home / ".bash_profile").exists() or (paths.home / ".bashrc").exists():
        if (paths.home / ".bash_profile").exists():
            targets.append((paths.home / ".bash_profile", "posix"))
        if (paths.home / ".bashrc").exists() or sh == "bash":
            targets.append((paths.home / ".bashrc", "posix"))
    if sh == "fish" or (paths.home / ".config" / "fish").exists():
        targets.append((paths.home / ".config" / "fish" / "conf.d" / "antigravity-cn.fish", "fish"))
    if not targets:
        targets.append((paths.home / ".profile", "posix"))
    return targets


def install_shell_env(
    paths: PlatformPaths,
    url: str,
    locale: str,
    shell_path: Optional[str] = None,
) -> List[Path]:
    written: List[Path] = []
    for rc_path, kind in detect_shell_rc_targets(paths, shell_path=shell_path):
        block = render_fish_env_block(url, locale) if kind == "fish" else render_posix_env_block(url, locale)
        existing = rc_path.read_text(encoding="utf-8") if rc_path.is_file() else ""
        base = _strip_marker_block(existing)
        new_text = (base + "\n" + block) if base else block
        atomic_write_text(rc_path, new_text)
        written.append(rc_path)
    return written


def uninstall_shell_env(paths: PlatformPaths, shell_path: Optional[str] = None) -> List[Path]:
    """Remove antigravity-cn marker blocks from all known shell rc files."""
    candidates = {p for p, _ in detect_shell_rc_targets(paths, shell_path=shell_path)}
    candidates.update(
        {
            paths.home / ".zshenv",
            paths.home / ".zshrc",
            paths.home / ".zprofile",
            paths.home / ".bashrc",
            paths.home / ".bash_profile",
            paths.home / ".profile",
            paths.home / ".config" / "fish" / "conf.d" / "antigravity-cn.fish",
        }
    )
    cleaned_paths: List[Path] = []
    for p in sorted(candidates):
        if not p.is_file():
            continue
        old = p.read_text(encoding="utf-8")
        if MARKER_BEGIN not in old:
            continue
        new_text = _strip_marker_block(old)
        if p.name == "antigravity-cn.fish" and not new_text.strip():
            p.unlink()
        else:
            atomic_write_text(p, new_text)
        cleaned_paths.append(p)
    return cleaned_paths


def collect_backup_targets(
    paths: PlatformPaths,
    include_shell: bool = True,
    include_service: bool = True,
    shell_path: Optional[str] = None,
) -> List[Tuple[str, str, Path, str]]:
    """Build deterministic list of ``(item_id, category, src_path, backup_relpath)`` prior to edits."""
    targets: List[Tuple[str, str, Path, str]] = [
        ("app_storage", "app_config", paths.app_storage_path, "app_config/app_storage.json"),
    ]
    if include_shell and paths.platform != "win32":
        for rc_path, kind in detect_shell_rc_targets(paths, shell_path=shell_path):
            rel = f"shell/{kind}_{rc_path.name.lstrip('.') or 'rc'}"
            targets.append((f"shell_{rc_path.name}", "shell_env", rc_path, rel))
    if include_service:
        desc = paths.autostart_descriptor
        targets.append(("autostart_service", "autostart_service", desc, f"service/{desc.name}"))
    if paths.config_file.is_file():
        targets.append(("repo_state_config", "repo_state", paths.config_file, "state/config.json"))
    if paths.legacy_app_storage_bak.is_file():
        targets.append(("legacy_home_bak", "legacy_cleanup", paths.legacy_app_storage_bak, "legacy_home/app_storage.json.antigravity-cn.bak"))
    legacy_cfg = paths.legacy_home_config_dir / "config.json"
    if legacy_cfg.is_file():
        targets.append(("legacy_home_config", "legacy_cleanup", legacy_cfg, "legacy_home/config.json"))
    return targets


def snapshot_windows_hkcu_env() -> Optional[Dict[str, Optional[str]]]:
    if sys.platform != "win32":
        return None
    import winreg  # type: ignore[import-not-found]

    snap: Dict[str, Optional[str]] = {}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_READ) as key:
        for name in ("AGY_DEV_UI_URL", "ANTIGRAVITY_LOCALE"):
            try:
                val, _ = winreg.QueryValueEx(key, name)
                snap[name] = str(val)
            except FileNotFoundError:
                snap[name] = None
    return snap


def detect_legacy_home_artifacts(paths: PlatformPaths) -> List[Path]:
    found: List[Path] = []
    if paths.legacy_app_storage_bak.exists():
        found.append(paths.legacy_app_storage_bak)
    if paths.legacy_home_config_dir.exists():
        found.append(paths.legacy_home_config_dir)
    return found


def cleanup_legacy_home_artifacts(paths: PlatformPaths, logger: Optional[RunLogger] = None) -> List[Path]:
    cleaned: List[Path] = []
    if paths.legacy_app_storage_bak.is_file():
        paths.legacy_app_storage_bak.unlink()
        cleaned.append(paths.legacy_app_storage_bak)
        if logger:
            logger.log("CLEANUP", f"Removed legacy home backup file: {paths.legacy_app_storage_bak}")
    if paths.legacy_home_config_dir.exists():
        shutil.rmtree(paths.legacy_home_config_dir)
        cleaned.append(paths.legacy_home_config_dir)
        if logger:
            logger.log("CLEANUP", f"Removed legacy home config dir: {paths.legacy_home_config_dir}")
    return cleaned


def is_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) != 0


def pick_port(preferred: int = DEFAULT_PORT, host: str = DEFAULT_HOST) -> int:
    try:
        with urllib.request.urlopen(f"http://{host}:{preferred}/__antigravity_cn_health__", timeout=0.6) as r:
            if r.status == 200:
                return preferred
    except Exception:
        pass
    if is_port_free(host, preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def build_macos_launchagent_plist(
    paths: PlatformPaths,
    python_exe: str,
    entrypoint: Path,
    ls_binary: Path,
    locale: str,
    port: int,
) -> bytes:
    payload = {
        "Label": MACOS_LABEL,
        "ProgramArguments": [
            python_exe,
            str(entrypoint),
            "serve",
            "--ls-binary",
            str(ls_binary),
            "--locale",
            locale,
            "--port",
            str(port),
            "--quiet",
        ],
        "WorkingDirectory": str(paths.repo_root),
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(paths.server_out_log),
        "StandardErrorPath": str(paths.server_err_log),
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML)


def install_macos_launchagent(
    paths: PlatformPaths,
    python_exe: str,
    entrypoint: Path,
    ls_binary: Path,
    locale: str,
    port: int,
) -> Path:
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    plist_path = paths.autostart_descriptor
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    plist_bytes = build_macos_launchagent_plist(paths, python_exe, entrypoint, ls_binary, locale, port)
    atomic_write_text(plist_path, plist_bytes.decode("utf-8"))
    uid = os.getuid()
    domain = f"gui/{uid}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{MACOS_LABEL}"], capture_output=True)
    res = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], capture_output=True, text=True)
    if res.returncode != 0:
        subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True)
        subprocess.run(["launchctl", "load", "-w", str(plist_path)], check=True, capture_output=True, text=True)
    return plist_path


def uninstall_macos_launchagent(paths: PlatformPaths) -> bool:
    plist_path = paths.autostart_descriptor
    existed = plist_path.exists()
    if existed:
        uid = os.getuid()
        subprocess.run(["launchctl", "bootout", f"gui/{uid}/{MACOS_LABEL}"], capture_output=True)
        subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True)
        plist_path.unlink()
    return existed


def build_linux_systemd_unit(
    paths: PlatformPaths,
    python_exe: str,
    entrypoint: Path,
    ls_binary: Path,
    locale: str,
    port: int,
) -> str:
    return (
        "[Unit]\n"
        "Description=AntiGravity CN Local UI Language Loopback Bridge\n"
        "After=default.target\n\n"
        "[Service]\n"
        f"WorkingDirectory={paths.repo_root}\n"
        f'ExecStart="{python_exe}" "{entrypoint}" serve --ls-binary "{ls_binary}" --locale "{locale}" --port {port} --quiet\n'
        f"StandardOutput=append:{paths.server_out_log}\n"
        f"StandardError=append:{paths.server_err_log}\n"
        "Restart=on-failure\n"
        "RestartSec=2\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )


def install_linux_service(
    paths: PlatformPaths,
    python_exe: str,
    entrypoint: Path,
    ls_binary: Path,
    locale: str,
    port: int,
) -> Tuple[str, Path]:
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    unit_path = paths.autostart_descriptor
    atomic_write_text(unit_path, build_linux_systemd_unit(paths, python_exe, entrypoint, ls_binary, locale, port))
    if shutil.which("systemctl"):
        r1 = subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        if r1.returncode == 0:
            r2 = subprocess.run(["systemctl", "--user", "enable", "--now", LINUX_SERVICE_NAME], capture_output=True)
            if r2.returncode == 0:
                return f"systemd:{unit_path}", unit_path
    out_f = paths.server_out_log.open("a", encoding="utf-8")
    err_f = paths.server_err_log.open("a", encoding="utf-8")
    proc = subprocess.Popen(
        [python_exe, str(entrypoint), "serve", "--ls-binary", str(ls_binary), "--locale", locale, "--port", str(port), "--quiet"],
        cwd=str(paths.repo_root),
        stdout=out_f,
        stderr=err_f,
        start_new_session=True,
    )
    out_f.close()
    err_f.close()
    atomic_write_text(paths.pid_file, f"{proc.pid}\n")
    return f"pid:{proc.pid}", unit_path


def uninstall_linux_service(paths: PlatformPaths) -> bool:
    removed = False
    unit_path = paths.autostart_descriptor
    if unit_path.exists():
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "disable", "--now", LINUX_SERVICE_NAME], capture_output=True)
        unit_path.unlink()
        if shutil.which("systemctl"):
            subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        removed = True
    if paths.pid_file.is_file():
        try:
            pid = int(paths.pid_file.read_text(encoding="utf-8").strip())
            os.kill(pid, 15)
        except Exception:
            pass
        paths.pid_file.unlink()
        removed = True
    return removed


def build_windows_startup_vbs(
    python_runner: str,
    entrypoint: Path,
    ls_binary: Path,
    locale: str,
    port: int,
) -> str:
    cmd = f'"{python_runner}" "{entrypoint}" serve --ls-binary "{ls_binary}" --locale "{locale}" --port {port} --quiet'
    return 'Set shell = CreateObject("WScript.Shell")\nshell.Run ' + json.dumps(cmd) + ", 0, False\n"


def install_windows_env_and_startup(
    paths: PlatformPaths,
    python_exe: str,
    entrypoint: Path,
    ls_binary: Path,
    locale: str,
    port: int,
    url: str,
) -> Tuple[str, Path]:
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        import ctypes
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "AGY_DEV_UI_URL", 0, winreg.REG_SZ, url)
            winreg.SetValueEx(key, "ANTIGRAVITY_LOCALE", 0, winreg.REG_SZ, locale)
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 2000, None)

    py_dir = Path(python_exe).parent
    pyw = py_dir / "pythonw.exe"
    runner = str(pyw if pyw.exists() else Path(python_exe))
    vbs_path = paths.autostart_descriptor
    atomic_write_text(vbs_path, build_windows_startup_vbs(runner, entrypoint, ls_binary, locale, port))
    if sys.platform == "win32":
        out_f = paths.server_out_log.open("a", encoding="utf-8")
        err_f = paths.server_err_log.open("a", encoding="utf-8")
        proc = subprocess.Popen(
            [runner, str(entrypoint), "serve", "--ls-binary", str(ls_binary), "--locale", locale, "--port", str(port), "--quiet"],
            cwd=str(paths.repo_root),
            stdout=out_f,
            stderr=err_f,
            creationflags=0x08000000 | 0x00000008,
        )
        out_f.close()
        err_f.close()
        atomic_write_text(paths.pid_file, f"{proc.pid}\n")
    return f"Startup:{vbs_path}", vbs_path


def uninstall_windows_env_and_startup(paths: PlatformPaths) -> bool:
    removed = False
    vbs_path = paths.autostart_descriptor
    if vbs_path.is_file():
        vbs_path.unlink()
        removed = True
    if paths.pid_file.is_file():
        try:
            pid = int(paths.pid_file.read_text(encoding="utf-8").strip())
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        except Exception:
            pass
        paths.pid_file.unlink()
        removed = True
    if sys.platform == "win32":
        import ctypes
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_ALL_ACCESS) as key:
            for name in ("AGY_DEV_UI_URL", "ANTIGRAVITY_LOCALE"):
                try:
                    winreg.DeleteValue(key, name)
                    removed = True
                except FileNotFoundError:
                    pass
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 2000, None)
    return removed


def stop_persistent_service(paths: PlatformPaths) -> bool:
    if paths.platform == "darwin":
        return uninstall_macos_launchagent(paths)
    if paths.platform == "win32":
        return uninstall_windows_env_and_startup(paths)
    return uninstall_linux_service(paths)


def check_health(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, timeout: float = 1.5) -> Optional[Dict[str, Any]]:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/__antigravity_cn_health__", timeout=timeout) as r:
            if r.status == 200:
                return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
    return None


def wait_for_health(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, timeout_s: float = 5.0) -> Optional[Dict[str, Any]]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = check_health(host=host, port=port, timeout=0.6)
        if res and res.get("ok"):
            return res
        time.sleep(0.15)
    return None


def check_login_shell_propagation(
    expected_url: str,
    expected_locale: str,
    shell_path: Optional[str] = None,
) -> Tuple[bool, str]:
    sh = shell_path or os.environ.get("SHELL") or "/bin/zsh"
    if sys.platform == "win32" or not Path(sh).exists():
        return False, f"Shell not found for simulation: {sh}"
    cmd_str = 'echo "__START__"; /usr/bin/env; echo "__END__"'
    if Path(sh).name in ("csh", "tcsh"):
        args = [sh, "-l"]
        stdin_data = cmd_str + "\n"
    else:
        args = [sh, "-i", "-l", "-c", cmd_str]
        stdin_data = None
    env = os.environ.copy()
    env["ANTIGRAVITY_RESOLVING_ENVIRONMENT"] = "1"
    env["DISABLE_AUTO_UPDATE"] = "true"
    env["ZSH_TMUX_AUTOSTARTED"] = "true"
    env["ZSH_TMUX_AUTOSTART"] = "false"
    try:
        r = subprocess.run(args, input=stdin_data, env=env, capture_output=True, text=True, timeout=8)
    except subprocess.TimeoutExpired:
        return False, f"{sh} timed out (>8s)"
    out = r.stdout
    s_idx = out.find("__START__")
    e_idx = out.find("__END__", s_idx + 9) if s_idx >= 0 else -1
    if s_idx < 0 or e_idx < 0:
        return False, f"{sh} did not emit env frame (rc={r.returncode})"
    parsed: Dict[str, str] = {}
    for ln in out[s_idx + 9 : e_idx].splitlines():
        if "=" in ln:
            k, v = ln.split("=", 1)
            parsed[k] = v
    got_url = parsed.get("AGY_DEV_UI_URL")
    got_loc = parsed.get("ANTIGRAVITY_LOCALE")
    ok = (got_url == expected_url) and (got_loc == expected_locale)
    return ok, f"shell={sh} AGY_DEV_UI_URL={got_url!r} ANTIGRAVITY_LOCALE={got_loc!r}"


def save_config(paths: PlatformPaths, data: Dict[str, Any]) -> None:
    data = dict(data)
    data["version"] = __version__
    data["updated_at"] = datetime.datetime.now().astimezone().isoformat()
    atomic_write_text(paths.config_file, json.dumps(data, indent=2, ensure_ascii=False) + "\n", mode=0o600)


def load_config(paths: PlatformPaths) -> Dict[str, Any]:
    if not paths.config_file.is_file():
        return {}
    try:
        parsed = json.loads(paths.config_file.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def service_management_commands(paths: PlatformPaths) -> List[str]:
    if paths.platform == "darwin":
        uid = os.getuid() if hasattr(os, "getuid") else "<uid>"
        return [
            f"launchctl print gui/{uid}/{MACOS_LABEL}",
            f"launchctl bootout gui/{uid}/{MACOS_LABEL}",
            f"cd \"{paths.repo_root}\" && ./uninstall.sh",
        ]
    if paths.platform == "win32":
        return [
            f"Get-Content \"{paths.autostart_descriptor}\"",
            f"cd \"{paths.repo_root}\"; .\\uninstall.ps1",
        ]
    return [
        f"systemctl --user status {LINUX_SERVICE_NAME}",
        f"systemctl --user disable --now {LINUX_SERVICE_NAME}",
        f"cd \"{paths.repo_root}\" && ./uninstall.sh",
    ]


def restore_from_backup(
    paths: PlatformPaths,
    selector: str = "latest",
    logger: Optional[RunLogger] = None,
) -> Tuple[Path, List[Dict[str, str]]]:
    """Stop persistent service and restore external files from a verified backup manifest."""
    manifest_path = resolve_backup_manifest(paths.backups_dir, selector=selector)
    manifest = verify_backup_manifest(manifest_path)
    backup_root = manifest_path.parent
    restored_actions: List[Dict[str, str]] = []

    stopped = stop_persistent_service(paths)
    if stopped:
        msg = f"Stopped & removed persistent service descriptor ({paths.autostart_descriptor})"
        restored_actions.append({"target": str(paths.autostart_descriptor), "action": "stopped_and_removed", "detail": msg})
        if logger:
            logger.log("RESTORE", msg)

    for item in manifest.get("items", []):
        cat = item.get("category")
        if cat in ("legacy_cleanup", "repo_state"):
            continue
        orig = Path(item["original_path"])
        if item.get("existed"):
            bak_file = backup_root / item["backup_relpath"]
            raw = bak_file.read_bytes()
            atomic_write_bytes(orig, raw, mode=item.get("mode"))
            got_hash = sha256_file(orig)
            if got_hash != item.get("sha256"):
                raise RuntimeError(f"Post-restore SHA-256 mismatch at {orig}")
            detail = f"Restored exact pre-change bytes from {bak_file} (sha256={got_hash[:12]}...)"
            restored_actions.append({"target": str(orig), "action": "restored_exact", "detail": detail})
            if logger:
                logger.log("RESTORE", f"{orig}: {detail}")
        else:
            if orig.is_file():
                if cat == "shell_env":
                    cur = orig.read_text(encoding="utf-8")
                    stripped = _strip_marker_block(cur)
                    if not stripped.strip():
                        orig.unlink()
                        detail = "Removed file created during installation (no user content remained)"
                    else:
                        atomic_write_text(orig, stripped)
                        detail = "Stripped antigravity-cn block while preserving later user lines"
                else:
                    orig.unlink()
                    detail = "Removed file created during installation"
                restored_actions.append({"target": str(orig), "action": "reverted_created", "detail": detail})
                if logger:
                    logger.log("RESTORE", f"{orig}: {detail}")

    # Restore Windows HKCU\Environment snapshot if present
    win_snap = backup_root / "windows" / "hkcu_environment.json"
    if paths.platform == "win32" and win_snap.is_file() and sys.platform == "win32":
        import ctypes
        import winreg  # type: ignore[import-not-found]

        prev_env = json.loads(win_snap.read_text(encoding="utf-8"))
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_ALL_ACCESS) as key:
            for name in ("AGY_DEV_UI_URL", "ANTIGRAVITY_LOCALE"):
                val = prev_env.get(name)
                if val is None:
                    try:
                        winreg.DeleteValue(key, name)
                    except FileNotFoundError:
                        pass
                else:
                    winreg.SetValueEx(key, name, 0, winreg.REG_SZ, str(val))
        ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 2000, None)
        restored_actions.append({"target": "HKCU\\Environment", "action": "restored_registry", "detail": f"Restored from {win_snap}"})

    if paths.config_file.is_file():
        paths.config_file.unlink()
        restored_actions.append({"target": str(paths.config_file), "action": "cleared", "detail": "Removed active repo state config.json"})

    return manifest_path, restored_actions
