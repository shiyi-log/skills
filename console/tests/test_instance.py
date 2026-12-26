"""模拟首次启动与实例复用，不启动进程或建立网络连接。"""

import os
import stat
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import instance
    import launch
    import server


class InstanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.enterContext(patch.dict(os.environ, {"HOME": str(self.home), "CODEX_HOME": str(self.home)}))

    def test_first_launch_creates_only_skills_and_permits_first_skill(self):
        self.enterContext(patch.object(sys, "argv", ["server.py"]))
        self.enterContext(patch.object(server, "baseline", return_value=nullcontext((self.home / "missing", ""))))
        make = self.enterContext(patch.object(server, "make_server"))
        with patch("builtins.print"):
            server.main()
        app = make.call_args.args[1]
        skills = self.home / "skills"
        self.assertEqual(list(self.home.iterdir()), [skills])
        self.assertEqual(stat.S_IMODE(skills.stat().st_mode) & 0o077, 0)
        self.assertEqual(app.run("library", {})["skills"], [])
        app.run("create", dict(id="first", title="首个技能", description="临时技能", body="# 内容"))
        instance.ensure_skills(self.home)
        self.assertEqual(app.run("detail", {"id": "first"})["body"], "# 内容")

    def test_missing_home_and_links_are_not_created_or_followed(self):
        absent = self.home / "absent"
        with patch.dict(os.environ, {"CODEX_HOME": str(absent)}), self.assertRaises(SystemExit):
            instance.codex_home()
        self.assertFalse(absent.exists())
        other = self.home / "other"
        other.mkdir()
        link = self.home / "link"
        link.symlink_to(other, target_is_directory=True)
        with patch.dict(os.environ, {"CODEX_HOME": str(link)}), self.assertRaises(SystemExit):
            instance.codex_home()
        (self.home / "skills").symlink_to(other, target_is_directory=True)
        with self.assertRaises(SystemExit):
            instance.ensure_skills(self.home)
        self.assertEqual(list(other.iterdir()), [])

    def test_file_is_preserved(self):
        existing = self.home / "skills"
        existing.write_bytes(b"existing")
        with self.assertRaises(SystemExit):
            instance.ensure_skills(self.home)
        self.assertEqual(existing.read_bytes(), b"existing")

    def test_launcher_requires_the_same_project_and_user_directory(self):
        app = server.Console(self.home, self.home / "missing", "")
        handler = Mock()
        handler.server.console = app
        server.Handler._respond(handler, 200, b"OK", "text/html")
        headers = dict(call.args for call in handler.send_header.call_args_list)
        current = headers["X-Console-Instance"]
        self.assertNotIn(str(self.home), current)
        connect = self.enterContext(patch.object(launch.http.client, "HTTPConnection"))
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = (server.STATIC / "index.html").read_bytes()
        response.getheader.side_effect = headers.get
        expected = instance.instance_id(launch.PROJECT, self.home)
        self.assertTrue(launch.available(expected))
        for other in (
            instance.instance_id(launch.PROJECT, self.home / "other"),
            instance.instance_id(self.home, self.home),
            None,
        ):
            with self.subTest(other=other), self.assertRaises(SystemExit):
                headers["X-Console-Instance"] = other
                launch.available(expected)


if __name__ == "__main__":
    unittest.main()
