"""macOS 双击启动器。复用已打开的界面，按本项目登记检查固定端口。"""

import http.client
import json
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from instance import codex_home, instance_id


PROJECT = Path(__file__).resolve().parent.parent
PORT = 8428
ADDRESS = ("127.0.0.1", PORT)
URL = f"http://127.0.0.1:{PORT}/"


def available(expected):
    conn = http.client.HTTPConnection(*ADDRESS, timeout=5)
    try:
        conn.request("GET", "/")
        response = conn.getresponse()
        data = response.read(8192)
        if (response.status == 200 and b'<meta name="console-key"' in data
                and b"Codex Skills" in data and b"/app.js" in data):
            if response.getheader("X-Console-Instance") != expected:
                raise SystemExit("检测到旧版控制台或不同项目、用户目录的实例。请核实后停止旧实例再打开。")
            return True
        raise SystemExit(f"端口 {PORT} 正在被其他服务使用，未作更改。")
    except ConnectionRefusedError:
        return False
    except (OSError, http.client.HTTPException):
        raise SystemExit("已有服务未能正常响应，请检查后重试。") from None
    finally:
        conn.close()


def check_project():
    registry = Path.home() / "Library/Application Support/LocalPortManager/registry.json"
    if not registry.exists():
        return
    try:
        entries = json.loads(registry.read_text())["projects"].values()
        owners = [p for p in entries if PORT in p["ports"]]
        if len(owners) != 1 or Path(owners[0]["path"]).resolve() != PROJECT:
            raise SystemExit(f"请在 LocalPortManager 中为当前项目核对端口 {PORT} 的登记。")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise SystemExit("无法核实本地端口登记，请检查 LocalPortManager。") from None


def main():
    check_project()
    home = codex_home()
    expected = instance_id(PROJECT, home)
    if not available(expected):
        # 在实际绑定前再探测一次，真正的并发冲突仍由监听套接字拒绝。
        with socket.socket() as probe:
            try:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(ADDRESS)
            except OSError:
                raise SystemExit(f"无法绑定端口 {PORT}，没有停止任何其他进程。") from None
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["CODEX_HOME"] = str(home)
        child = subprocess.Popen(
            [sys.executable, "-B", str(PROJECT / "console/server.py"), "--port", str(PORT)],
            cwd=PROJECT, env=env, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 50
        while not available(expected):
            if child.poll() is not None or time.monotonic() > deadline:
                raise SystemExit("启动未完成，请在项目目录运行 console/.venv/bin/python console/server.py 查看提示。")
            time.sleep(0.25)
    print("本地技能控制台", URL)
    if "--no-open" not in sys.argv:
        webbrowser.open(URL)


if __name__ == "__main__":
    main()
