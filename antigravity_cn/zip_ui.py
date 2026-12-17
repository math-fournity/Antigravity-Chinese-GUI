"""Embedded ZIP UI extractor and hot-reloading loopback HTTP server.

Reads official frontend assets (including ``i18n/zh-CN.json``) directly from
Antigravity's installed ``language_server`` binary via streaming ``PK\\x05\\x06``
EOCD scanning, keeping only the embedded UI ZIP (~10 MB) in memory.
"""

from __future__ import annotations

import dataclasses
import functools
import http.server
import io
import json
import mimetypes
import os
import posixpath
import re
import socketserver
import struct
import threading
import time
import urllib.parse
import zipfile
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from . import DEFAULT_HOST, DEFAULT_LOCALE, DEFAULT_PORT

_EOCD_SIG = b"PK\x05\x06"
_CD_SIG = b"PK\x01\x02"
_HEAD_CLOSE_RE = re.compile(rb"</head>", re.IGNORECASE)
_BODY_CLOSE_RE = re.compile(rb"</body>", re.IGNORECASE)

CONTENT_TYPES: Dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".wasm": "application/wasm",
    ".txt": "text/plain; charset=utf-8",
    ".map": "application/json; charset=utf-8",
}


@dataclasses.dataclass(frozen=True)
class EmbeddedUiMetadata:
    zip_start: int
    zip_end: int
    entry_count: int
    locales: List[str]
    locale_string_counts: Dict[str, int]


def _scan_eocd_candidates(f, file_size: int, chunk_size: int = 4 * 1024 * 1024) -> Iterator[int]:
    """Yield EOCD offsets lazily from EOF backward so tail UI zips match without reading full binary."""
    overlap = 65536 + 22
    pos = file_size
    last_yielded: Optional[int] = None
    while pos > 0:
        start = max(0, pos - chunk_size)
        read_end = min(file_size, pos + overlap) if pos < file_size else file_size
        f.seek(start)
        buf = f.read(read_end - start)
        search_from = len(buf)
        while True:
            idx = buf.rfind(_EOCD_SIG, 0, search_from)
            if idx < 0:
                break
            abs_off = start + idx
            if last_yielded is None or abs_off < last_yielded:
                last_yielded = abs_off
                yield abs_off
            search_from = idx
        if start == 0:
            break
        pos = start


def _try_open_ui_zip_at(f, file_size: int, eocd_off: int) -> Optional[Tuple[int, int, bytes]]:
    if eocd_off + 22 > file_size:
        return None
    f.seek(eocd_off + 4)
    hdr = f.read(18)
    if len(hdr) < 18:
        return None
    disk, cd_disk, _entries_disk, entries_total, cd_size, cd_offset, comment_len = struct.unpack(
        "<HHHHIIH", hdr
    )
    end = eocd_off + 22 + comment_len
    if disk != 0 or cd_disk != 0 or entries_total == 0 or cd_size == 0 or end > file_size:
        return None
    zip_start = eocd_off - cd_size - cd_offset
    cd_start = eocd_off - cd_size
    if zip_start < 0 or cd_start < zip_start:
        return None
    # Verify central directory header signature before allocating full UI slice
    f.seek(cd_start)
    if f.read(4) != _CD_SIG:
        return None
    f.seek(zip_start)
    blob = f.read(end - zip_start)
    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
        names = set(zf.namelist())
        if "index.html" in names and any(n.startswith("i18n/") and n.endswith(".json") for n in names):
            return (zip_start, end, blob)
    except zipfile.BadZipFile:
        return None
    return None


def load_embedded_ui_zip(binary_path: str | Path) -> Tuple[zipfile.ZipFile, EmbeddedUiMetadata]:
    """Locate and open the embedded frontend ZIP inside ``language_server``."""
    p = Path(binary_path)
    if not p.is_file():
        raise FileNotFoundError(f"language_server binary not found: {p}")
    file_size = p.stat().st_size
    with p.open("rb") as f:
        for eocd_off in _scan_eocd_candidates(f, file_size):
            hit = _try_open_ui_zip_at(f, file_size, eocd_off)
            if hit is not None:
                zip_start, zip_end, blob = hit
                zf = zipfile.ZipFile(io.BytesIO(blob))
                names = zf.namelist()
                locales: List[str] = []
                counts: Dict[str, int] = {}
                for name in sorted(names):
                    if name.startswith("i18n/") and name.endswith(".json"):
                        loc = name[len("i18n/") : -len(".json")]
                        if loc:
                            locales.append(loc)
                            try:
                                data = json.loads(zf.read(name))
                                if isinstance(data, dict):
                                    counts[loc] = len(data)
                            except Exception:
                                pass
                return zf, EmbeddedUiMetadata(
                    zip_start=zip_start,
                    zip_end=zip_end,
                    entry_count=len(names),
                    locales=locales,
                    locale_string_counts=counts,
                )
    raise ValueError(
        f"No embedded UI archive with i18n/*.json found in {p}. "
        "Installed version may be older than v2.41.1 (e.g. v2.38.0 does not bundle i18n packs)."
    )


def build_boot_script(locale: str) -> bytes:
    """Build inline boot snippet executed after language_server's __APP_CONFIG__ script."""
    loc_json = json.dumps(locale)
    js = (
        "<script id=\"antigravity-cn-boot\">"
        "(function(){"
        "var c=window.__APP_CONFIG__||(window.__APP_CONFIG__={});"
        "c.devMode=true;"
        f"try{{if(!(new URLSearchParams(window.location.search).get(\"locale\")))c.locale={loc_json};}}catch(e){{c.locale={loc_json};}}"
        "try{"
        "var k=\"jetski.developer.customFlagOverrides\";"
        "var raw=window.localStorage&&window.localStorage.getItem(k);"
        "var cur={};"
        "if(raw){try{cur=JSON.parse(raw)||{};}catch(e){cur={};}}"
        "if(cur&&typeof cur===\"object\"&&!Array.isArray(cur)&&cur[\"enable-i18n\"]!==true){"
        "cur[\"enable-i18n\"]=true;"
        "window.localStorage.setItem(k,JSON.stringify(cur));"
        "}"
        "}catch(e){}"
        "})();"
        "</script>"
    )
    return js.encode("utf-8")


def inject_index_html(raw_html: bytes, locale: str) -> bytes:
    """Inject devMode + i18n bootstrap script right before </head>."""
    if b'id="antigravity-cn-boot"' in raw_html:
        return raw_html
    snippet = build_boot_script(locale)
    if _HEAD_CLOSE_RE.search(raw_html):
        return _HEAD_CLOSE_RE.sub(snippet + b"</head>", raw_html, count=1)
    if _BODY_CLOSE_RE.search(raw_html):
        return _BODY_CLOSE_RE.sub(snippet + b"</body>", raw_html, count=1)
    return raw_html + snippet


def guess_content_type(rel_path: str) -> str:
    ext = posixpath.splitext(rel_path)[1].lower()
    if ext in CONTENT_TYPES:
        return CONTENT_TYPES[ext]
    guessed, _ = mimetypes.guess_type(rel_path)
    if guessed:
        if guessed.startswith("text/") or guessed in ("application/javascript", "application/json"):
            return f"{guessed}; charset=utf-8"
        return guessed
    return "application/octet-stream"


def normalize_zip_rel_path(url_path: str) -> Optional[str]:
    """Normalize HTTP path safely into an archive member path, blocking traversal."""
    parsed = urllib.parse.urlsplit(url_path)
    raw = urllib.parse.unquote(parsed.path)
    parts = [p for p in raw.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        return None
    if not parts:
        return "index.html"
    return "/".join(parts)


class ZipUiArchiveStore:
    """Thread-safe container that auto-reloads embedded UI ZIP when the binary changes."""

    def __init__(
        self,
        binary_path: str | Path,
        locale: str = DEFAULT_LOCALE,
        stat_interval_s: float = 2.0,
    ) -> None:
        self.binary_path = Path(binary_path)
        self.locale = locale
        self.stat_interval_s = stat_interval_s
        self._lock = threading.RLock()
        self._last_stat_check = 0.0
        self._sig: Optional[Tuple[int, int, int]] = None
        self._zf: Optional[zipfile.ZipFile] = None
        self._names: set[str] = set()
        self.metadata: Optional[EmbeddedUiMetadata] = None
        self.reload(force=True)

    @staticmethod
    def _stat_sig(p: Path) -> Tuple[int, int, int]:
        st = p.stat()
        return (st.st_mtime_ns, st.st_ino, st.st_size)

    def reload(self, force: bool = False, check_stat: bool = False) -> bool:
        with self._lock:
            now = time.monotonic()
            if not force and not check_stat and (now - self._last_stat_check) < self.stat_interval_s:
                return False
            self._last_stat_check = now
            try:
                sig = self._stat_sig(self.binary_path)
            except FileNotFoundError:
                if self._zf is not None and not force:
                    return False
                raise
            if not force and self._zf is not None and sig == self._sig:
                return False
            try:
                zf, meta = load_embedded_ui_zip(self.binary_path)
            except Exception:
                # Keep previous archive if binary is mid-update, unless initial load
                if self._zf is not None and not force:
                    return False
                raise
            old_zf = self._zf
            self._zf = zf
            self._names = set(zf.namelist())
            self.metadata = meta
            self._sig = sig
            if old_zf is not None:
                try:
                    old_zf.close()
                except Exception:
                    pass
            return True

    def get_asset(self, url_path: str, check_reload: bool = False) -> Optional[Tuple[bytes, str, bool]]:
        rel = normalize_zip_rel_path(url_path)
        if rel is None:
            return None
        with self._lock:
            self.reload(force=False, check_stat=(check_reload or rel == "index.html"))
            if self._zf is None:
                return None
            target = rel
            if target not in self._names:
                if f"{target}/index.html" in self._names:
                    target = f"{target}/index.html"
                else:
                    return None
            data = self._zf.read(target)
            is_index = target == "index.html"
            if is_index:
                data = inject_index_html(data, self.locale)
            return data, guess_content_type(target), is_index


class _ReusableThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _ZipUiRequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    store: ZipUiArchiveStore
    quiet: bool

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        if not getattr(self, "quiet", False):
            super().log_message(format, *args)

    def _send_bytes(self, status: int, body: bytes, content_type: str, no_store: bool = False, head_only: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if no_store:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _handle(self, head_only: bool) -> None:
        if self.path == "/__antigravity_cn_health__":
            meta = self.store.metadata
            payload = json.dumps(
                {
                    "ok": True,
                    "locale": self.store.locale,
                    "binary": str(self.store.binary_path),
                    "binary_modified": False,
                    "entries": meta.entry_count if meta else 0,
                }
            ).encode("utf-8")
            self._send_bytes(200, payload, "application/json; charset=utf-8", no_store=True, head_only=head_only)
            return
        res = self.store.get_asset(self.path, check_reload=(self.path in ("/", "/index.html")))
        if res is None:
            self._send_bytes(404, b"Not Found", "text/plain; charset=utf-8", no_store=True, head_only=head_only)
            return
        data, ctype, is_index = res
        self._send_bytes(200, data, ctype, no_store=is_index, head_only=head_only)

    def do_GET(self) -> None:  # noqa: N802
        self._handle(head_only=False)

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle(head_only=True)


def create_server(
    binary_path: str | Path,
    locale: str = DEFAULT_LOCALE,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    quiet: bool = True,
) -> Tuple[_ReusableThreadingHTTPServer, ZipUiArchiveStore]:
    store = ZipUiArchiveStore(binary_path=binary_path, locale=locale)

    class BoundHandler(_ZipUiRequestHandler):
        pass

    BoundHandler.store = store
    BoundHandler.quiet = quiet
    srv = _ReusableThreadingHTTPServer((host, port), BoundHandler)
    return srv, store
