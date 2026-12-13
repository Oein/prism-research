"""a5000 Mod Manager GUI -- a WebView/local-web front end over the ext-cmd USB engine.

Reuses the shape of the BIONZ X (a6400) Mod Manager GUI (tools/mod_manager_gui.py): an authenticated
localhost HTTP server serves a small UI and dispatches ``POST /api/<method>`` to an API object that
wraps the camera engine.  The engine is the a5000 one
(:mod:`src.a5000.mod_manager.camera_service`), driven over the stock-MTP ``a5kusbx`` channel; it
has no shared runtime with the a6400 engine, so this front end is self-contained (it does not import
the a6400 package, which pulls in pyelftools and the whole BIONZ X engine).

    python tools/a5000_mod_manager_gui.py                 # launch the WebView app (needs pywebview)
    python tools/a5000_mod_manager_gui.py --web           # headless: print the URL and serve
    python tools/a5000_mod_manager_gui.py --socket H:P    # drive the emulator's A5KU cable
"""
from __future__ import annotations

import argparse
import base64
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import threading
from typing import Any
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.a5000.mod_manager.camera_service import CameraService, Payloads  # noqa: E402
from src.a5000.mod_manager.extcmd import ExtCmdError  # noqa: E402

UI_DIR = Path(__file__).resolve().parent / "a5000_mod_manager_ui"
#: Methods the UI may POST to, by name.  Everything else is rejected.
API_METHODS = (
    "connect", "status", "ensure_loader", "push_loader", "inject_loader", "reapply",
    "list_mods", "import_mod", "remove_mod", "set_menu", "set_apply", "read_log",
)


class A5000ModManagerApi:
    """Bridge object the UI calls.  Each method returns a JSON-able value or raises."""

    def __init__(self, *, socket_addr: str | None = None, payloads_dir: str | None = None):
        self.socket_addr = socket_addr
        self.payloads_dir = payloads_dir
        self.svc: CameraService | None = None

    # -- lifecycle ----------------------------------------------------------
    def _payloads(self) -> Payloads:
        return Payloads.from_dir(self.payloads_dir) if self.payloads_dir else Payloads()

    def connect(self, socket: str | None = None) -> dict[str, Any]:
        if socket is not None:
            self.socket_addr = socket or None
        self.svc = CameraService(payloads=self._payloads(), socket_addr=self.socket_addr)
        self.svc.connect()
        return self.status()

    def attach(self, svc: CameraService) -> None:
        """Test hook: use an already-connected service instead of opening a cable."""
        self.svc = svc

    @property
    def _s(self) -> CameraService:
        if self.svc is None:
            raise ExtCmdError("not connected: press Connect first")
        return self._reload_payloads()

    def _reload_payloads(self) -> CameraService:
        if self.payloads_dir and not self.svc.payloads.ready:
            self.svc.payloads = self._payloads()
        return self.svc

    # -- proxied engine calls ----------------------------------------------
    def status(self) -> dict[str, Any]:
        return self._s.status().to_dict()

    def ensure_loader(self) -> dict[str, Any]:
        return self._s.ensure_loader()

    def push_loader(self) -> dict[str, Any]:
        return self._s.push_loader()

    def inject_loader(self, force: bool = False) -> dict[str, Any]:
        return self._s.inject_loader(force=force)

    def reapply(self) -> dict[str, Any]:
        return self._s.reapply()

    def list_mods(self) -> list[dict[str, Any]]:
        return self._s.list_mods()

    def import_mod(self, filename: str, base64_data: str) -> dict[str, Any]:
        return self._s.import_mod_bytes(filename, base64.b64decode(base64_data))

    def remove_mod(self, filename: str) -> dict[str, Any]:
        self._s.remove_mod(filename)
        return {"removed": filename}

    def set_menu(self, on: bool) -> dict[str, Any]:
        self._s.set_menu(bool(on))
        return {"menu": bool(on)}

    def set_apply(self, on: bool) -> dict[str, Any]:
        self._s.set_apply(bool(on))
        return {"apply": bool(on)}

    def read_log(self) -> dict[str, Any]:
        return {"log": self._s.read_log()}


_STATIC_MIME = {".html": "text/html", ".css": "text/css", ".js": "application/javascript",
                ".json": "application/json", ".svg": "image/svg+xml"}
MAX_BODY = 8 * 1024 * 1024  # a mod push is base64 of <= a few MiB


def create_web_server(api: A5000ModManagerApi, *, ui_dir: Path = UI_DIR, host: str = "127.0.0.1",
                      port: int = 0, token: str | None = None) -> tuple[ThreadingHTTPServer, str]:
    """Authenticated localhost server: static UI on GET, ``/api/<method>`` dispatch on POST."""
    session_token = token or secrets.token_urlsafe(24)
    resolved_ui = Path(ui_dir).resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a: Any) -> None:
            return

        def _json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _allowed(self) -> set[str]:
            p = self.server.server_port
            return {f"127.0.0.1:{p}", f"localhost:{p}"} if host in ("127.0.0.1", "localhost") else {f"{host}:{p}"}

        def _origin_ok(self, *, is_post: bool) -> bool:
            if self.headers.get("Host") not in self._allowed():
                return False
            if is_post:
                origin = self.headers.get("Origin")
                if origin is not None and origin not in {f"http://{h}" for h in self._allowed()}:
                    return False
                sfs = self.headers.get("Sec-Fetch-Site")
                if sfs is not None and sfs not in ("same-origin", "none"):
                    return False
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._origin_ok(is_post=False):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            parsed = urlparse(self.path).path
            rel = "index.html" if parsed in ("", "/") else parsed.lstrip("/")
            cand = (resolved_ui / rel).resolve()
            if not cand.is_relative_to(resolved_ui) or not cand.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            data = cand.read_bytes()
            ctype = _STATIC_MIME.get(cand.suffix.lower(), "application/octet-stream")
            if cand.name == "index.html":
                data = data.decode("utf-8").replace(
                    "</head>", f'  <meta name="mm-token" content="{session_token}">\n</head>', 1
                ).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self) -> None:  # noqa: N802
            if not self._origin_ok(is_post=True):
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Forbidden host or origin"})
                return
            if self.headers.get("X-ModManager-Token") != session_token:
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Invalid session token"})
                return
            name = urlparse(self.path).path[len("/api/"):]
            if not self.path.startswith("/api/") or name not in API_METHODS:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": f"Unknown API method: {name}"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length > MAX_BODY:
                    self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "Payload too large"})
                    return
                raw = self.rfile.read(length) if length > 0 else b"{}"
                kwargs = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                if not isinstance(kwargs, dict):
                    raise ValueError("JSON body must be an object")
                result = getattr(api, name)(**kwargs)
                self._json(HTTPStatus.OK, {"ok": True, "data": result})
            except Exception as exc:  # surfaced to the UI as a toast
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})

    return ThreadingHTTPServer((host, port), Handler), session_token


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--web", action="store_true", help="headless: print the URL and serve (no WebView)")
    ap.add_argument("--socket", help="emulator A5KU address HOST:PORT")
    ap.add_argument("--payloads-dir", help="mods_loader build dir (a5kinject2 + mods_loader.so)")
    ap.add_argument("--port", type=int, default=0)
    args = ap.parse_args(argv)

    api = A5000ModManagerApi(socket_addr=args.socket, payloads_dir=args.payloads_dir)
    server, token = create_web_server(api, port=args.port)
    url = f"http://127.0.0.1:{server.server_port}/?t={token}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print("a5000 Mod Manager serving at", url)

    if args.web:
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            return 0
    try:
        import webview
    except ImportError:
        print("pywebview not installed; open the URL above in a browser, or use --web.")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            return 0
    else:
        window = webview.create_window("a5000 Mod Manager", url, width=1080, height=760)
        webview.start()
        del window
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
