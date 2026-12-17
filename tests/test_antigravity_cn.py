"""Automated unit and integration tests for antigravity-cn (public AI-SOP & repo-docs release)."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

from antigravity_cn import audit_manager, cli
from antigravity_cn.config_manager import (
    PlatformPaths,
    build_linux_systemd_unit,
    build_macos_launchagent_plist,
    check_macos_tcc_warning,
    discover_installation,
    install_shell_env,
    read_enable_i18n_flag,
    uninstall_shell_env,
    update_app_storage,
)
from antigravity_cn.zip_ui import (
    _scan_eocd_candidates,
    create_server,
    inject_index_html,
    load_embedded_ui_zip,
    normalize_zip_rel_path,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for k, v in entries.items():
            zf.writestr(k, v)
    return buf.getvalue()


def _make_fake_ls_binary(path: Path, zh_count: int = 3, with_trailing_sig: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    zip1 = _make_zip_bytes({"lib/worker.js": b"console.log(1);"})
    zh_dict = {str(1000 + i): {"message": f"中文文案_{i}"} for i in range(zh_count)}
    en_dict = {str(1000 + i): {"message": f"English_{i}"} for i in range(zh_count)}
    zip2 = _make_zip_bytes(
        {
            "index.html": b"<!doctype html><html><head><title>App</title></head><body><div id='root'></div></body></html>",
            "main.js": b"console.log('ui');",
            "sound/done.mp3": b"ID3dummy",
            "i18n/zh-CN.json": json.dumps(zh_dict, ensure_ascii=False).encode("utf-8"),
            "i18n/en.json": json.dumps(en_dict).encode("utf-8"),
        }
    )
    prefix = b"\xcf\xfa\xed\xfe" + (b"\x00" * 1024) + b"PK\x05\x06fake" + (b"\xff" * 2048)
    suffix = (b"\xaa\xbb\xcc\xdd" * 512) if with_trailing_sig else b""
    path.write_bytes(prefix + zip1 + b"\x00" * 256 + zip2 + suffix)


class TestZipUiExtractionAndInjection(unittest.TestCase):
    def test_locate_embedded_zip_with_prefix_zip1_noise_and_mac_signature_trailer(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ls_bin = Path(td) / "language_server"
            _make_fake_ls_binary(ls_bin, zh_count=5, with_trailing_sig=True)
            zf, meta = load_embedded_ui_zip(ls_bin)
            try:
                self.assertEqual(meta.locales, ["en", "zh-CN"])
                self.assertEqual(meta.locale_string_counts["zh-CN"], 5)
                self.assertIn("index.html", zf.namelist())
                self.assertIn("i18n/zh-CN.json", zf.namelist())
            finally:
                zf.close()

    def test_backward_chunk_scanner_handles_boundary_crossings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ls_bin = Path(td) / "language_server"
            _make_fake_ls_binary(ls_bin, zh_count=2, with_trailing_sig=True)
            fsize = ls_bin.stat().st_size
            with ls_bin.open("rb") as f:
                cands = list(_scan_eocd_candidates(f, fsize, chunk_size=128))
            self.assertGreaterEqual(len(cands), 2)
            self.assertEqual(cands, sorted(set(cands), reverse=True))

    def test_missing_i18n_binary_raises_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ls_bin = Path(td) / "language_server"
            zip1 = _make_zip_bytes({"main.js": b"hello"})
            ls_bin.write_bytes(b"\x00" * 256 + zip1)
            with self.assertRaises(ValueError) as ctx:
                load_embedded_ui_zip(ls_bin)
            self.assertIn("v2.41.1", str(ctx.exception))

    def test_inject_index_html_idempotent_and_safe(self) -> None:
        raw = b"<html><HEAD><script>window.__APP_CONFIG__={locale:'en'};</script></HEAD><body></body></html>"
        out = inject_index_html(raw, "zh-CN")
        self.assertIn(b'id="antigravity-cn-boot"', out)
        self.assertIn(b"c.devMode=true;", out)
        self.assertIn(b'"zh-CN"', out)
        self.assertEqual(inject_index_html(out, "zh-CN"), out)

    def test_normalize_zip_rel_path_blocks_traversal(self) -> None:
        self.assertEqual(normalize_zip_rel_path("/"), "index.html")
        self.assertEqual(normalize_zip_rel_path("/main.js?v=123"), "main.js")
        self.assertEqual(normalize_zip_rel_path("/i18n/zh-CN.json?v=abc"), "i18n/zh-CN.json")
        self.assertIsNone(normalize_zip_rel_path("/../../etc/passwd"))
        self.assertIsNone(normalize_zip_rel_path("/%2e%2e/secret"))

    def test_http_server_serves_assets_health_head_and_hot_reloads(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ls_bin = Path(td) / "language_server"
            _make_fake_ls_binary(ls_bin, zh_count=4)
            srv, store = create_server(ls_bin, locale="zh-CN", port=0, quiet=True)
            store.stat_interval_s = 0.0
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/__antigravity_cn_health__") as r:
                    health = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(health["ok"])
                    self.assertEqual(health["locale"], "zh-CN")
                    self.assertFalse(health["binary_modified"])

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as r:
                    html = r.read().decode("utf-8")
                    self.assertIn('id="antigravity-cn-boot"', html)
                    self.assertEqual(r.headers.get("Cache-Control"), "no-store")

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/sound/done.mp3") as r:
                    self.assertEqual(r.headers.get("Content-Type"), "audio/mpeg")
                    self.assertEqual(r.read(), b"ID3dummy")

                req_head = urllib.request.Request(f"http://127.0.0.1:{port}/i18n/zh-CN.json?v=1", method="HEAD")
                with urllib.request.urlopen(req_head) as r:
                    self.assertEqual(r.status, 200)
                    self.assertEqual(r.headers.get("Content-Type"), "application/json; charset=utf-8")
                    self.assertGreater(int(r.headers.get("Content-Length", "0")), 20)

                _make_fake_ls_binary(ls_bin, zh_count=9)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/i18n/zh-CN.json") as r:
                    reloaded = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(len(reloaded), 9)

                with self.assertRaises(urllib.error.HTTPError) as err_ctx:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/../etc/passwd")
                self.assertEqual(err_ctx.exception.code, 404)
                err_ctx.exception.close()
            finally:
                srv.shutdown()
                srv.server_close()


class TestConfigAndAuditWorkflow(unittest.TestCase):
    def test_app_storage_preserves_other_keys_and_never_creates_home_bak(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            storage = Path(td) / "Antigravity" / "app_storage.json"
            storage.parent.mkdir(parents=True)
            storage.write_text(
                json.dumps(
                    {
                        "autoCheckForUpdates": "false",
                        "jetski.developer.customFlagOverrides": json.dumps({"other-flag": False}),
                    }
                ),
                encoding="utf-8",
            )
            updated = update_app_storage(storage, enable=True)
            self.assertEqual(updated["autoCheckForUpdates"], "false")
            self.assertTrue(read_enable_i18n_flag(storage))
            self.assertFalse((storage.parent / "app_storage.json.antigravity-cn.bak").exists())

            reverted = update_app_storage(storage, enable=False)
            self.assertIsNone(read_enable_i18n_flag(storage))
            self.assertEqual(json.loads(reverted["jetski.developer.customFlagOverrides"]), {"other-flag": False})
            self.assertEqual(reverted["autoCheckForUpdates"], "false")

    def test_shell_env_guarded_by_ANTIGRAVITY_RESOLVING_ENVIRONMENT_in_real_zsh(self) -> None:
        if not Path("/bin/zsh").exists():
            self.skipTest("/bin/zsh unavailable")
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            repo = Path(td) / "repo"
            home.mkdir()
            repo.mkdir()
            paths = PlatformPaths.detect(home_dir=home, platform_name="darwin", repo_root=repo)
            zshenv = home / ".zshenv"
            zshenv.write_text("# user existing content\nexport FOO_BAR=keep_me\n", encoding="utf-8")

            written = install_shell_env(paths, url="http://127.0.0.1:18769", locale="zh-CN", shell_path="/bin/zsh")
            self.assertIn(zshenv.resolve(), [p.resolve() for p in written])
            install_shell_env(paths, url="http://127.0.0.1:18770", locale="zh-TW", shell_path="/bin/zsh")
            content = zshenv.read_text(encoding="utf-8")
            self.assertEqual(content.count("# >>> antigravity-cn >>>"), 1)
            self.assertIn("keep_me", content)

            clean_env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
            r_cli = subprocess.run(
                ["/bin/zsh", "-i", "-l", "-c", 'printf "%s|%s|%s" "${AGY_DEV_UI_URL:-NONE}" "${ANTIGRAVITY_LOCALE:-NONE}" "${FOO_BAR:-NONE}"'],
                env=clean_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_cli.stdout.strip(), "NONE|NONE|keep_me")

            agy_env = dict(clean_env, ANTIGRAVITY_RESOLVING_ENVIRONMENT="1")
            r_app = subprocess.run(
                ["/bin/zsh", "-i", "-l", "-c", 'printf "%s|%s" "${AGY_DEV_UI_URL:-NONE}" "${ANTIGRAVITY_LOCALE:-NONE}"'],
                env=agy_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_app.stdout.strip(), "http://127.0.0.1:18770|zh-TW")

            uninstall_shell_env(paths, shell_path="/bin/zsh")
            restored = zshenv.read_text(encoding="utf-8")
            self.assertNotIn("antigravity-cn", restored)
            self.assertIn("export FOO_BAR=keep_me", restored)

    def test_launchagent_and_systemd_point_to_repo_and_docs_logs_no_background_qos(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "antigravity-cn"
            repo.mkdir()
            paths = PlatformPaths.detect(home_dir=base / "home", platform_name="darwin", repo_root=repo)
            plist_xml = build_macos_launchagent_plist(
                paths,
                "/usr/bin/python3",
                paths.repo_entrypoint,
                Path("/Applications/Antigravity.app/Contents/Resources/bin/language_server"),
                "zh-CN",
                18769,
            ).decode("utf-8")
            self.assertIn("io.antigravity.cn", plist_xml)
            self.assertIn(str(paths.repo_entrypoint), plist_xml)
            self.assertIn(str(paths.server_err_log), plist_xml)
            self.assertIn("<key>WorkingDirectory</key>", plist_xml)
            self.assertNotIn("ProcessType", plist_xml)

            paths_lin = PlatformPaths.detect(home_dir=base / "home", platform_name="linux", repo_root=repo)
            unit = build_linux_systemd_unit(
                paths_lin,
                "/usr/bin/python3",
                paths_lin.repo_entrypoint,
                Path("/opt/Antigravity/resources/bin/language_server"),
                "zh-CN",
                18769,
            )
            self.assertIn("ExecStart=", unit)
            self.assertIn(str(paths_lin.server_out_log), unit)
            self.assertIn("WantedBy=default.target", unit)

    def test_plan_readonly_and_macos_tcc_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            home = base / "home"
            dl_repo = home / "Downloads" / "antigravity-cn"
            dl_repo.mkdir(parents=True)
            ls_bin = base / "ls_dir" / "language_server"
            _make_fake_ls_binary(ls_bin, zh_count=5)

            paths = PlatformPaths.detect(home_dir=home, platform_name="darwin", repo_root=dl_repo)
            warn = check_macos_tcc_warning(paths)
            self.assertIsNotNone(warn)
            assert warn is not None
            self.assertIn("Downloads", warn)

            # Plan via subprocess must be strictly read-only
            env = os.environ.copy()
            env["HOME"] = str(home)
            env["SHELL"] = "/bin/zsh"
            env["ANTIGRAVITY_CN_REPO_ROOT"] = str(dl_repo)
            env["PYTHONPATH"] = str(REPO_ROOT)
            res = subprocess.run(
                [sys.executable, str(REPO_ROOT / "antigravity-cn.py"), "plan", "--ls-binary", str(ls_bin), "--json"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            plan = json.loads(res.stdout)
            self.assertFalse(plan["binary_modified"])
            self.assertTrue(plan["persistent_service"]["persistent"])
            self.assertIn("Downloads", plan["macos_tcc_warning"])
            # Ensure zero files created anywhere during plan
            self.assertFalse((dl_repo / "docs").exists())
            self.assertFalse((home / ".config" / "antigravity-cn").exists())

    def test_non_tty_install_requires_yes_and_failed_backup_aborts_before_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            home = base / "home"
            repo = base / "repo"
            (home / "Library" / "Application Support" / "Antigravity").mkdir(parents=True)
            storage = home / "Library" / "Application Support" / "Antigravity" / "app_storage.json"
            orig_storage = '{"keep": true}\n'
            storage.write_text(orig_storage, encoding="utf-8")
            zshenv = home / ".zshenv"
            orig_zsh = "export KEEP_Z=1\n"
            zshenv.write_text(orig_zsh, encoding="utf-8")
            repo.mkdir()
            ls_bin = base / "language_server"
            _make_fake_ls_binary(ls_bin, zh_count=4)

            # 1) Non-TTY subprocess without --yes must refuse with rc=4 and leave files untouched
            env = {"HOME": str(home), "SHELL": "/bin/zsh", "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "ANTIGRAVITY_CN_REPO_ROOT": str(repo), "PYTHONPATH": str(REPO_ROOT)}
            r_no_yes = subprocess.run(
                [sys.executable, str(REPO_ROOT / "antigravity-cn.py"), "install", "--ls-binary", str(ls_bin), "--no-service"],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_no_yes.returncode, 4)
            self.assertEqual(storage.read_text(encoding="utf-8"), orig_storage)
            self.assertEqual(zshenv.read_text(encoding="utf-8"), orig_zsh)

            # 2) Simulated backup verification failure must abort with rc=5 before ANY mutation
            paths = PlatformPaths.detect(home_dir=home, platform_name="darwin", repo_root=repo)
            with mock.patch("antigravity_cn.cli.PlatformPaths.detect", return_value=paths), \
                 mock.patch("antigravity_cn.audit_manager.sha256_file", return_value="corrupted_hash"):
                rc = cli.main(["install", "--ls-binary", str(ls_bin), "--no-service", "--yes"])
            self.assertEqual(rc, 5)
            self.assertEqual(storage.read_text(encoding="utf-8"), orig_storage)
            self.assertEqual(zshenv.read_text(encoding="utf-8"), orig_zsh)
            self.assertFalse(paths.config_file.exists())

    def test_repo_docs_backup_audit_legacy_cleanup_and_exact_restore_zero_home_clutter(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            home = base / "home"
            repo = base / "repo"
            app_dir = home / "Library" / "Application Support" / "Antigravity"
            app_dir.mkdir(parents=True)
            storage = app_dir / "app_storage.json"
            orig_storage = json.dumps({"autoCheckForUpdates": "false", "theme": "dark"}, indent=2) + "\n"
            storage.write_text(orig_storage, encoding="utf-8")

            # Seed legacy v1.0.0 home clutter that must be backed up & removed!
            legacy_bak = app_dir / "app_storage.json.antigravity-cn.bak"
            legacy_bak.write_text('{"old_bak": true}\n', encoding="utf-8")
            legacy_cfg_dir = home / ".config" / "antigravity-cn"
            (legacy_cfg_dir / "runtime").mkdir(parents=True)
            (legacy_cfg_dir / "config.json").write_text('{"port": 18769}\n', encoding="utf-8")

            zshenv = home / ".zshenv"
            orig_zsh = "# user z\nexport MY_VAR=abc\n"
            zshenv.write_text(orig_zsh, encoding="utf-8")
            repo.mkdir()
            ls_bin = base / "language_server"
            _make_fake_ls_binary(ls_bin, zh_count=6)

            paths = PlatformPaths.detect(home_dir=home, platform_name="darwin", repo_root=repo)
            with mock.patch("antigravity_cn.cli.PlatformPaths.detect", return_value=paths):
                rc = cli.main(["install", "--ls-binary", str(ls_bin), "--no-service", "--yes"])
            self.assertEqual(rc, 0)

            # Assert legacy home clutter removed and zero new .bak / ~/.config/antigravity-cn created
            self.assertFalse(legacy_bak.exists())
            self.assertFalse(legacy_cfg_dir.exists())
            self.assertTrue(read_enable_i18n_flag(storage))

            # Assert all backups, logs, state, audit live inside <repo>/docs/
            self.assertTrue((paths.audit_dir / "latest.md").is_file())
            self.assertTrue((paths.audit_dir / "latest.json").is_file())
            audit_json = json.loads((paths.audit_dir / "latest.json").read_text(encoding="utf-8"))
            self.assertFalse(audit_json["binary_modified"])
            self.assertEqual(audit_json["action"], "install")
            self.assertTrue(Path(audit_json["backup_manifest"]).is_file())
            audit_manager.verify_backup_manifest(Path(audit_json["backup_manifest"]))
            self.assertTrue(Path(audit_json["log_path"]).is_file())
            self.assertTrue(paths.config_file.is_file())

            # Suppose user appended custom lines to .zshenv or did not; verify restore returns storage & zshenv byte-exact!
            with mock.patch("antigravity_cn.cli.PlatformPaths.detect", return_value=paths):
                rc_res = cli.main(["restore", "--backup", "latest", "--yes"])
            self.assertEqual(rc_res, 0)
            self.assertEqual(storage.read_text(encoding="utf-8"), orig_storage)
            self.assertEqual(zshenv.read_text(encoding="utf-8"), orig_zsh)
            self.assertFalse(paths.config_file.exists())
            restore_json = json.loads((paths.audit_dir / "latest.json").read_text(encoding="utf-8"))
            self.assertEqual(restore_json["action"], "restore")

            # Also verify uninstall when shell file did NOT exist prior to install preserves later user lines
            zshenv.unlink()
            with mock.patch("antigravity_cn.cli.PlatformPaths.detect", return_value=paths):
                cli.main(["install", "--ls-binary", str(ls_bin), "--no-service", "--yes"])
                zshenv.write_text(zshenv.read_text(encoding="utf-8") + "\nexport ADDED_LATER=99\n", encoding="utf-8")
                cli.main(["restore", "--backup", "latest", "--yes"])
            self.assertEqual(zshenv.read_text(encoding="utf-8").strip(), "export ADDED_LATER=99")

    def test_public_ai_sop_docs_and_gitignore_integrity(self) -> None:
        agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        rule = (REPO_ROOT / ".agents" / "rules" / "antigravity-cn.md").read_text(encoding="utf-8")
        claude = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")

        home_str = str(Path.home())
        for doc in (agents, readme, rule):
            self.assertIn("docs/", doc)
            if len(home_str) > 3:
                self.assertNotIn(home_str, doc)
            self.assertNotIn("<your-repo-url>", doc)
        self.assertIn("Command + Q", agents)
        self.assertIn("Step 0", agents)
        self.assertIn("Step 1", agents)
        self.assertIn("AGENTS.md", claude)
        self.assertIn("二进制", readme)
        self.assertIn("对话轨迹", readme)
        self.assertIn("非侵入", readme)
        self.assertIn("https://github.com/math-fournity/Antigravity-Chinese-GUI", readme)
        self.assertNotIn("English README", readme)
        self.assertIn("docs/backups/*", gitignore)
        self.assertIn("docs/audit/*", gitignore)
        self.assertIn("docs/logs/*", gitignore)
        self.assertIn("docs/state/*", gitignore)


class TestOfficialV2411Integration(unittest.TestCase):
    def test_official_v2411_language_server_extraction_and_serving(self) -> None:
        zip_env = os.environ.get("ANTIGRAVITY_CN_TEST_ZIP", "").strip()
        if not zip_env:
            self.skipTest("Set ANTIGRAVITY_CN_TEST_ZIP=/path/to/Antigravity-2.41.1.zip to run binary integration check")
        official_zip = Path(zip_env)
        if not official_zip.is_file():
            self.skipTest(f"Official zip not found at {official_zip}")
        with tempfile.TemporaryDirectory() as td:
            ls_path = Path(td) / "language_server"
            with zipfile.ZipFile(official_zip) as outer:
                with outer.open("Antigravity.app/Contents/Resources/bin/language_server") as src, ls_path.open("wb") as dst:
                    import shutil

                    shutil.copyfileobj(src, dst)

            paths = PlatformPaths.detect(home_dir=Path(td), platform_name="darwin", repo_root=Path(td) / "repo")
            inst = discover_installation(paths, explicit_path=ls_path)
            self.assertIsNotNone(inst)
            assert inst is not None and inst.ui_meta is not None
            self.assertEqual(inst.ui_meta.locale_string_counts["zh-CN"], 6957)
            self.assertIn("zh-TW", inst.ui_meta.locales)

            srv, _store = create_server(ls_path, locale="zh-CN", port=0, quiet=True)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/i18n/zh-CN.json") as r:
                    zh = json.loads(r.read().decode("utf-8"))
                    self.assertEqual(len(zh), 6957)
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/") as r:
                    html = r.read().decode("utf-8")
                    self.assertIn('id="antigravity-cn-boot"', html)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
