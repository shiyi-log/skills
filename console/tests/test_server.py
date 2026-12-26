"""在临时用户目录和本机随机端口验证技能控制台的 HTTP 行为。"""

import json
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import server


class ConsoleHTTPTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "codex"
        self.skills = self.home / "skills"
        self.skills.mkdir(parents=True)
        self.release = Path(temp.name) / "release"
        self.release.mkdir()
        self.state = Mock(spec=server.CodexState)
        self.state.status.return_value = {"demo": True}
        app = server.Console(self.home, self.release, "v1.0.0", state=self.state)
        self.httpd = server.make_server(0, app)
        self.addCleanup(self.httpd.server_close)
        self.assertEqual(self.httpd.server_address[0], "127.0.0.1")
        thread = threading.Thread(target=self.httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.httpd.shutdown)
        self.host = f"127.0.0.1:{self.httpd.server_port}"
        self.sample = dict(id="demo", title="演示", description="临时技能", body="# 初始说明")

    def post(self, action, values=None, *, headers=None, expected=200):
        request = {
            "Host": self.host,
            "Origin": f"http://{self.host}",
            "Content-Type": "application/json",
            "X-Console-Key": self.httpd.token,
        }
        request.update(headers or {})
        connection = HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            connection.request(
                "POST", "/api/" + action, json.dumps(values if values is not None else {}),
                {key: value for key, value in request.items() if value is not None},
            )
            response = connection.getresponse()
            data = json.loads(response.read())
            self.assertEqual(response.status, expected, data)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
            if expected >= 400:
                self.assertIn("error", data)
                self.assertNotIn(str(self.home), data["error"])
            return data
        finally:
            connection.close()

    def test_requires_local_host_matching_origin_and_session_key(self):
        # 只更换请求头，所有连接仍指向同一测试服务。
        for headers in (
            {"Host": "other.invalid", "Origin": "http://other.invalid"},
            {"Origin": f"http://localhost:{self.httpd.server_port}"},
            {"Origin": None},
            {"X-Console-Key": None},
            {"X-Console-Key": "wrong"},
        ):
            with self.subTest(headers=headers):
                self.post("create", self.sample, headers=headers, expected=403)
                self.post("library", headers=headers, expected=403)
        self.assertEqual(list(self.skills.iterdir()), [])
        self.state.status.assert_not_called()
        self.post("create", self.sample, headers={"Content-Type": "text/plain"}, expected=400)
        self.post("create", [self.sample], expected=400)
        self.assertEqual(list(self.skills.iterdir()), [])

    def test_create_edit_compare_and_restore_with_stale_revision_guards(self):
        item = {"id": "demo"}
        self.assertEqual(self.post("create", self.sample)["id"], "demo")
        old = self.post("detail", item)
        self.assertEqual(old["body"], self.sample["body"])
        manual = self.post("backup", {"ids": ["demo"]})
        self.assertEqual(manual["kind"], "manual")
        edit = {**item, "revision": old["revision"], "body": "# 新说明"}
        edited = self.post("edit", edit)
        self.post("edit", {**edit, "body": "过期写入"}, expected=409)
        target = {**item, "source": manual["id"]}
        diff = self.post("compare", target)
        self.assertEqual([file["path"] for file in diff["files"]], ["SKILL.md"])
        self.assertIn("-# 新说明", diff["files"][0]["diff"])
        self.assertIn("+# 初始说明", diff["files"][0]["diff"])
        self.assertEqual(diff["sourceRevision"], old["revision"])
        restore = {**target, "revision": diff["revision"], "sourceRevision": diff["sourceRevision"]}
        self.post("restore", {**restore, "revision": old["revision"]}, expected=409)
        self.post("restore", {**restore, "sourceRevision": "stale"}, expected=409)
        self.assertEqual(self.post("detail", item)["body"], edit["body"])
        restored = self.post("restore", restore)
        self.assertEqual(self.post("detail", item)["revision"], old["revision"])
        self.assertEqual(self.post("compare", target)["files"], [])
        backups = {row["id"]: row["kind"] for row in self.post("backups")}
        self.assertEqual(backups, {
            manual["id"]: "manual", edited["backup"]: "auto", restored["backup"]: "auto",
        })
        undo = self.post("compare", {**item, "source": restored["backup"]})
        self.assertEqual(undo["sourceRevision"], diff["revision"])

    def test_library_and_toggle_use_only_the_injected_state(self):
        self.post("create", self.sample)
        library = self.post("library", {"refresh": True})
        self.state.status.assert_called_once_with(force=True)
        self.assertEqual(library["version"], "v1.0.0")
        self.assertTrue(library["skills"][0]["enabled"])
        self.state.set_enabled.return_value = False
        response = self.post("toggle", {"id": "demo", "enabled": False})
        self.state.set_enabled.assert_called_once_with("demo", False)
        self.assertIs(response["enabled"], False)

    def test_only_skill_directories_can_be_read_or_modified(self):
        outside = self.home / "outside"
        outside.mkdir()
        entry = outside / "SKILL.md"
        entry.write_text("临时目录外的标记", encoding="utf-8")
        (self.skills / "linked").symlink_to(outside, target_is_directory=True)
        for name in ("../outside", "linked"):
            with self.subTest(name=name):
                self.post("detail", {"id": name}, expected=409)
                self.post("create", {**self.sample, "id": name}, expected=409)
                self.post("backup", {"ids": [name]}, expected=409)
        self.assertEqual(self.post("library")["skills"], [])
        self.assertEqual(self.post("backups"), [])
        self.assertEqual(entry.read_text(encoding="utf-8"), "临时目录外的标记")
        self.assertFalse((outside / "agents").exists())


if __name__ == "__main__":
    unittest.main()
