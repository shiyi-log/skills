"""本地技能控制台。静态资源和文件操作均由本机提供。"""

import argparse
import io
import json
import os
import re
import secrets
import subprocess
import tarfile
import tempfile
import threading
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from codex_state import CodexState, StateError
from skill_editor import create_skill, edit_skill
from skill_store import SkillStore, SkillError


BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/catalog.js": ("catalog.js", "text/javascript"),
    "/icons.svg": ("icons.svg", "image/svg+xml"),
    "/landscape.js": ("landscape.js", "text/javascript"),
    "/logo.svg": ("logo.svg", "image/svg+xml"),
}
MAX_INPUT = 512 * 1024


@contextmanager
def baseline(repo: Path):
    """只从本地标签读取发行文件，工作区中的临时修改不会成为恢复来源。"""
    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], timeout=15, stderr=subprocess.DEVNULL,
        )

    with tempfile.TemporaryDirectory(prefix="skills-release-") as folder:
        try:
            tags = git("tag", "--list", "v*", "--sort=-v:refname").decode().splitlines()
            tag = next(t for t in tags if re.fullmatch(r"v\d+\.\d+\.\d+", t))
            export = git("archive", "--format=tar", f"refs/tags/{tag}", "--", "skills")
            with tarfile.open(fileobj=io.BytesIO(export)) as archive:
                if any(not (m.isfile() or m.isdir()) for m in archive):
                    raise ValueError("异常的发行目录")
                archive.extractall(folder, filter="data")
            location = Path(folder) / "skills"
        except (OSError, subprocess.SubprocessError, StopIteration, tarfile.TarError, ValueError):
            location, tag = Path(folder) / "unavailable", ""
        yield location, tag


class Console:
    def __init__(self, home, release, version, state=None):
        self.store = SkillStore(home, release)
        self.state = state if state is not None else CodexState(home)
        self.version = version
        self.lock = threading.RLock()
        self.display_path = str(home / "skills")
        if home == Path.home() / ".codex":
            self.display_path = "~/.codex/skills"

    def run(self, action, values):
        with self.lock:
            return self._run(action, values)

    def _run(self, action, values):
        def string(key):
            value = values.get(key)
            if not isinstance(value, str):
                raise SkillError("请求参数不完整，请刷新重试。")
            return value

        if action == "library":
            rows = self.store.list_skills()
            warning = ""
            try:
                states = self.state.status(force=values.get("refresh") is True)
            except StateError as e:
                warning = str(e)
                try:
                    states = self.state.status()
                except StateError:
                    states = {}
            for item in rows:
                item["enabled"] = states.get(item["id"])
            return {"skills": rows, "version": self.version,
                    "path": self.display_path, "warning": warning}
        if action == "backups":
            return self.store.backups()
        if action == "backup":
            names = values.get("ids")
            if not isinstance(names, list) or len(names) > 1000:
                raise SkillError("请检查所选技能。")
            return self.store.backup(names)

        name = string("id")
        if action == "detail":
            return self.store.detail(name)
        if action == "toggle":
            return {"enabled": self.state.set_enabled(name, values.get("enabled"))}
        if action == "compare":
            return self.store.compare(name, string("source"))
        if action == "restore":
            return self.store.restore(name, string("source"), string("revision"), string("sourceRevision"))
        if action == "create":
            return create_skill(self.store, name, string("title"), string("description"), string("body"))
        if action == "edit":
            return edit_skill(self.store, name, string("revision"), string("body"))
        raise SkillError("未找到对应操作。")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # 不记载本地目录、技能内容或请求头。

    def _respond(self, code, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                         "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        return self.headers.get_all("Host") in (
            [f"127.0.0.1:{self.server.server_port}"], [f"localhost:{self.server.server_port}"],
        )

    def do_GET(self):
        if not self._host_ok():
            return self._respond(403, {"error": "仅允许本机访问。"})
        asset = ASSETS.get(self.path.partition("?")[0])
        if not asset:
            return self._respond(404, {"error": "路径不存在。"})
        filename, mime = asset
        data = (STATIC / filename).read_bytes()
        if filename == "index.html":
            data = data.replace(b"__LOCAL_TOKEN__", self.server.token.encode())
        self._respond(200, data, mime)

    def do_POST(self):
        # 所有技能读取与写入均要求同源请求和本次进程的随机令牌。
        if (not self._host_ok()
                or self.headers.get_all("Origin") != ["http://" + self.headers["Host"]]
                or not secrets.compare_digest(self.headers.get("X-Console-Key", "").encode(), self.server.token.encode())):
            return self._respond(403, {"error": "本地会话已失效，请刷新页面。"})
        if (not self.path.startswith("/api/") or self.headers.get_content_type() != "application/json"
                or self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1):
            return self._respond(400, {"error": "请求格式无效。"})
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= MAX_INPUT:
                return self._respond(413, {"error": "请求过大或为空。"})
            self.connection.settimeout(10)
            data = json.loads(self.rfile.read(length).decode())
            if not isinstance(data, dict):
                raise ValueError
            result = self.server.console.run(self.path[5:], data)
        except (SkillError, StateError) as e:
            return self._respond(409, {"error": str(e)})
        except (ValueError, RecursionError, TimeoutError):
            return self._respond(400, {"error": "请求无效或超时。"})
        except Exception:
            return self._respond(500, {"error": "本次操作未能完成，请刷新并检查本地目录权限。"})
        self._respond(200, result)


def make_server(port, console):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.console = console
    server.token = secrets.token_urlsafe(32)
    return server


def main():
    parser = argparse.ArgumentParser(description="本地 Codex 技能管理控制台")
    parser.add_argument("--port", type=int, default=8428)
    parser.add_argument("--open", action="store_true", help="启动后打开浏览器")
    args = parser.parse_args()
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().absolute()
    if not (home / "skills").is_dir():
        parser.error("找不到用户技能目录，请先确认 CODEX_HOME。")
    with baseline(BASE.parent) as (release, version):
        with make_server(args.port, Console(home, release, version)) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"本地技能控制台  {url}", flush=True)
            if args.open:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
