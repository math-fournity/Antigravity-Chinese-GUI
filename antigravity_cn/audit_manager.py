"""Repo-local backup+SHA256 verification, modification logs, audit reports, and exact restore."""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


@dataclasses.dataclass
class BackupItem:
    item_id: str
    category: str
    original_path: str
    existed: bool
    mode: Optional[int]
    size_bytes: int
    sha256: Optional[str]
    backup_relpath: Optional[str]
    verified: bool


class RunLogger:
    """Append-only modification log writer stored strictly inside repo ``docs/logs/``."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.events: List[str] = []

    def log(self, stage: str, message: str) -> None:
        ts = datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
        line = f"[{ts}] [{stage}] {message}"
        self.events.append(line)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path: Path, data: bytes, mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if mode is not None:
            os.chmod(tmp_path, mode)
        elif path.exists():
            os.chmod(tmp_path, path.stat().st_mode & 0o777)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def atomic_write_text(path: Path, text: str, mode: Optional[int] = None) -> None:
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def new_run_id(action: str) -> str:
    now = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    pid = os.getpid()
    return f"{action}-{now}-{pid}"


def create_and_verify_backup(
    backups_dir: Path,
    run_id: str,
    targets: List[Tuple[str, str, Path, str]],
    extra_json_snapshots: Optional[Dict[str, Any]] = None,
    logger: Optional[RunLogger] = None,
) -> Tuple[Path, List[BackupItem], Path]:
    """Back up every pre-change target into ``docs/backups/<run-id>/`` and verify SHA-256.

    ``targets`` is a list of ``(item_id, category, src_path, backup_relpath)``.
    Raises ``RuntimeError`` immediately if any existing file fails backup verification.
    """
    backup_root = backups_dir / run_id
    backup_root.mkdir(parents=True, exist_ok=True)
    records: List[BackupItem] = []

    for item_id, category, src_path, rel_str in targets:
        if src_path.is_file():
            raw = src_path.read_bytes()
            src_hash = sha256_bytes(raw)
            src_mode = src_path.stat().st_mode & 0o777
            dst = backup_root / rel_str
            atomic_write_bytes(dst, raw, mode=src_mode)

            # Mandatory post-write verification against original bytes
            dst_hash = sha256_file(dst)
            dst_size = dst.stat().st_size
            if dst_hash != src_hash or dst_size != len(raw):
                raise RuntimeError(
                    f"Backup verification failed for {src_path} -> {dst}: "
                    f"expected sha256={src_hash} size={len(raw)}, got sha256={dst_hash} size={dst_size}"
                )
            rec = BackupItem(
                item_id=item_id,
                category=category,
                original_path=str(src_path),
                existed=True,
                mode=src_mode,
                size_bytes=dst_size,
                sha256=dst_hash,
                backup_relpath=rel_str,
                verified=True,
            )
            records.append(rec)
            if logger:
                logger.log("BACKUP", f"Verified backup {item_id}: {src_path} -> {dst} ({dst_size} B, sha256={dst_hash[:12]}...)")
        else:
            rec = BackupItem(
                item_id=item_id,
                category=category,
                original_path=str(src_path),
                existed=False,
                mode=None,
                size_bytes=0,
                sha256=None,
                backup_relpath=None,
                verified=True,
            )
            records.append(rec)
            if logger:
                logger.log("BACKUP", f"Recorded absent pre-state {item_id}: {src_path} (did not exist before change)")

    if extra_json_snapshots:
        for rel_name, payload in extra_json_snapshots.items():
            snap_path = backup_root / rel_name
            encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            atomic_write_bytes(snap_path, encoded, mode=0o600)
            if sha256_file(snap_path) != sha256_bytes(encoded):
                raise RuntimeError(f"Backup snapshot verification failed: {snap_path}")
            if logger:
                logger.log("BACKUP", f"Verified snapshot {snap_path} ({len(encoded)} B)")

    manifest_path = backup_root / "manifest.json"
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "created_at": datetime.datetime.now().astimezone().isoformat(),
        "backup_dir": str(backup_root),
        "items": [dataclasses.asdict(r) for r in records],
        "extra_snapshots": sorted((extra_json_snapshots or {}).keys()),
    }
    atomic_write_text(manifest_path, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", mode=0o600)

    # Confirm manifest readable and structurally valid before returning
    loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
    if loaded.get("run_id") != run_id or len(loaded.get("items", [])) != len(records):
        raise RuntimeError(f"Manifest verification failed at {manifest_path}")
    if logger:
        logger.log("BACKUP", f"Backup manifest verified and sealed: {manifest_path} ({len(records)} items)")

    return backup_root, records, manifest_path


def verify_backup_manifest(manifest_path: Path) -> Dict[str, Any]:
    """Validate that a backup manifest and all backed-up files on disk match recorded SHA-256."""
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Backup manifest not found: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    backup_root = manifest_path.parent
    for item in manifest.get("items", []):
        if item.get("existed"):
            rel = item.get("backup_relpath")
            if not rel:
                raise RuntimeError(f"Manifest entry missing backup_relpath: {item}")
            bp = backup_root / rel
            if not bp.is_file():
                raise FileNotFoundError(f"Backed-up file missing: {bp}")
            got_hash = sha256_file(bp)
            if got_hash != item.get("sha256"):
                raise RuntimeError(f"Checksum mismatch for {bp}: expected {item.get('sha256')}, got {got_hash}")
    return manifest


def resolve_backup_manifest(backups_dir: Path, selector: str = "latest") -> Path:
    if not backups_dir.is_dir():
        raise FileNotFoundError(f"No backups directory at {backups_dir}")
    if selector == "latest":
        candidates = sorted(
            (p for p in backups_dir.iterdir() if p.is_dir() and (p / "manifest.json").is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not candidates:
            raise FileNotFoundError(f"No verified backup manifests found under {backups_dir}")
        return candidates[0] / "manifest.json"
    p = Path(selector)
    if p.is_file():
        return p
    if (backups_dir / selector / "manifest.json").is_file():
        return backups_dir / selector / "manifest.json"
    raise FileNotFoundError(f"Backup selector {selector!r} not found under {backups_dir}")


def write_audit_artifacts(
    audit_dir: Path,
    run_id: str,
    audit_data: Dict[str, Any],
    logger: Optional[RunLogger] = None,
) -> Tuple[Path, Path, Path, Path]:
    """Write per-run and ``latest`` auditable records (Markdown + JSON) inside ``docs/audit/``."""
    audit_dir.mkdir(parents=True, exist_ok=True)
    md_path = audit_dir / f"{run_id}.md"
    json_path = audit_dir / f"{run_id}.json"
    latest_md = audit_dir / "latest.md"
    latest_json = audit_dir / "latest.json"

    json_text = json.dumps(audit_data, indent=2, ensure_ascii=False) + "\n"
    md_text = render_audit_markdown(audit_data)

    atomic_write_text(json_path, json_text, mode=0o600)
    atomic_write_text(md_path, md_text, mode=0o600)
    atomic_write_text(latest_json, json_text, mode=0o600)
    atomic_write_text(latest_md, md_text, mode=0o600)

    if logger:
        logger.log("AUDIT", f"Wrote audit records: {md_path}, {json_path}, {latest_md}")
    return md_path, json_path, latest_md, latest_json


def render_audit_markdown(data: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"# antigravity-cn 操作审计记录（`{data.get('run_id', '')}`）")
    lines.append("")
    lines.append(f"- **操作类型**：`{data.get('action', '')}`")
    lines.append(f"- **执行时间**：`{data.get('timestamp', '')}`")
    lines.append(f"- **仓库根目录**：`{data.get('repo_root', '')}`")
    lines.append(f"- **操作日志路径**：`{data.get('log_path', '')}`")
    lines.append(f"- **是否修改官方二进制或 `.app`/`app.asar`**：**{'否（零二进制修改，官方签名完整保留）' if not data.get('binary_modified') else '是'}**")
    if data.get("ls_binary"):
        lines.append(f"- **目标客户端 (`language_server`)**：`{data['ls_binary']}`（version=`{data.get('app_version') or 'unknown'}`, sha256=`{data.get('ls_sha256') or 'n/a'}`）")
    if data.get("locale"):
        lines.append(f"- **配置语言**：`{data['locale']}`（回环服务地址：`{data.get('service_url', '')}`）")
    lines.append("")

    lines.append("## 1. 改前备份清单（统一保存在仓库 `docs/backups/`）")
    lines.append("")
    lines.append(f"- **备份目录**：`{data.get('backup_dir', '无')}`")
    lines.append(f"- **备份清单 (`manifest.json`)**：`{data.get('backup_manifest', '无')}`")
    lines.append("")
    backup_items = data.get("backup_items", [])
    if backup_items:
        lines.append("| 项 ID | 分类 | 原始路径 | 改前是否存在 | 字节数 | SHA-256 | 备份相对路径 | 校验状态 |")
        lines.append("|---|---|---|---:|---:|---|---|---|")
        for it in backup_items:
            lines.append(
                f"| `{it.get('item_id')}` | `{it.get('category')}` | `{it.get('original_path')}` | "
                f"`{it.get('existed')}` | {it.get('size_bytes', 0)} | `{it.get('sha256') or '-'}` | "
                f"`{it.get('backup_relpath') or '-'}` | `{it.get('verified')}` |"
            )
    else:
        lines.append("- 本次操作未生成新文件备份（例如纯状态复原）。")
    lines.append("")

    lines.append("## 2. 实际变更明细（改了什么 / 写了哪里）")
    lines.append("")
    changes = data.get("changes", [])
    if changes:
        for ch in changes:
            lines.append(f"- **{ch.get('target')}**（`{ch.get('action')}`）：{ch.get('detail')}")
    else:
        lines.append("- 无外部配置改动。")
    lines.append("")

    lines.append("## 3. 持久化后台自启动服务状态与说明")
    lines.append("")
    svc = data.get("service", {})
    lines.append(f"- **服务机制**：`{svc.get('kind', 'unknown')}`（原因：{svc.get('why', '零改二进制前提下本地提供 devMode 注入与官方内置 i18n 资源')}）")
    lines.append(f"- **自启动持久化**：`{svc.get('persistent', False)}`")
    lines.append(f"- **自启描述文件路径**：`{svc.get('descriptor_path', '无')}`")
    lines.append(f"- **监听地址与健康检查**：`{svc.get('url', '无')}`（running=`{svc.get('running', False)}`）")
    lines.append(f"- **服务输出日志（仓内）**：`{svc.get('stdout_log', '')}` / `{svc.get('stderr_log', '')}`")
    if svc.get("management_commands"):
        lines.append("- **查看 / 停用 / 卸载命令**：")
        for cmd in svc["management_commands"]:
            lines.append(f"  - `{cmd}`")
    lines.append("")

    lines.append("## 4. 仓库内相关目录坐标与精确回滚指南（供用户或 AI 审计恢复）")
    lines.append("")
    paths_summary = data.get("repo_paths", {})
    for label, pval in paths_summary.items():
        lines.append(f"- **{label}**：`{pval}`")
    lines.append("")
    lines.append("### 如何一键还原或卸载")
    lines.append("```bash")
    lines.append(f"cd \"{data.get('repo_root', '.')}\"")
    if data.get("backup_dir"):
        lines.append(f"# 按本次改前快照逐文件精确还原（推荐）：")
        lines.append(f"python3 antigravity-cn.py restore --backup \"{Path(str(data['backup_dir'])).name}\" --yes")
    lines.append("# 或彻底卸载配置并停用自启后台服务：")
    lines.append("./uninstall.sh --yes")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)
