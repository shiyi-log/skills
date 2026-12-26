"""用临时用户目录验证技能状态和本地 Codex 协议，不调用真实用户的 CLI。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

try:
    from console import codex_state
except ModuleNotFoundError:
    import codex_state


class CodexStateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.config = self.home / "config.toml"
        self.state = codex_state.CodexState(self.home)
        self.demo = self.add_skill("demo")
        self.add_skill(".system")

    def add_skill(self, name):
        folder = self.home / "skills" / name
        folder.mkdir(parents=True)
        entry = folder / "SKILL.md"
        entry.write_text(f"---\nname: {name}\ndescription: 示例\n---\n说明", encoding="utf-8")
        return entry

    def cli(self, *responses):
        # 只替换本地子进程管道。测试既不启动外部服务，也不读写用户环境。
        proc = Mock()
        proc.wait = AsyncMock(return_value=0)
        proc.stdin.drain = AsyncMock()
        lines = [json.dumps(r).encode() + b"\n" for r in responses]
        proc.stdout.readline = AsyncMock(side_effect=lines + [b""])
        self.enterContext(patch.object(codex_state.asyncio, "create_subprocess_exec", return_value=proc))
        return proc

    def scan(self, request, enabled):
        item = {"scope": "user", "path": str(self.demo), "name": "demo", "enabled": enabled}
        return {"id": request, "result": {"data": [{"skills": [item]}]}}

    def test_config_is_read_only_and_only_applies_to_exact_path_or_name(self):
        self.assertEqual(self.state.status(), {"demo": True})
        self.add_skill("demo-plus")
        self.add_skill("demo-extra")
        self.add_skill("demo-other")
        data = (
            f'[[skills.config]]\npath = "{self.demo}"\nenabled = false\n'
            '[[skills.config]]\nname = "demo-plus"\nenabled = false\n'
            '[[skills.config]]\nname = "demo-extra"\nenabled = true\n'
            f'[[skills.config]]\npath = "{self.home}/other/demo-other/SKILL.md"\nenabled = false\n'
        )
        self.config.write_text(data, encoding="utf-8")
        self.assertEqual(self.state.status(), {
            "demo": False, "demo-plus": False, "demo-extra": True, "demo-other": True,
        })
        self.assertEqual(self.config.read_text(encoding="utf-8"), data)

    def test_invalid_entries_and_links_never_start_a_writer(self):
        (self.home / "skills/linked").symlink_to(self.demo.parent)
        link = self.add_skill("linked-file")
        link.unlink()
        link.symlink_to(self.demo)
        with patch.object(self.state, "_run") as writer:
            for name in (".system", "../demo", "linked-file", "linked", "missing", "demo/.."):
                with self.subTest(name=name), self.assertRaises(codex_state.StateError):
                    self.state.set_enabled(name, True)
            with self.assertRaises(codex_state.StateError):
                self.state.set_enabled("demo", 1)
            self.config.symlink_to(self.demo)
            with self.assertRaises(codex_state.StateError):
                self.state.set_enabled("demo", False)
            writer.assert_not_called()

    def test_invalid_toml_does_not_expose_contents(self):
        self.config.write_text('value = "placeholder-private-data', encoding="utf-8")
        with self.assertRaises(codex_state.StateError) as raised:
            self.state.status()
        self.assertNotIn("placeholder-private-data", str(raised.exception))

    def test_official_path_writer_reloads_and_checks_the_effective_state(self):
        proc = self.cli(
            {"id": 1, "result": {"codexHome": str(self.home)}},
            {"method": "skills/changed"},
            self.scan(2, True),
            {"id": 3, "result": {"effectiveEnabled": False}},
            self.scan(4, False),
        )
        self.assertIs(self.state.set_enabled("demo", False), False)
        requests = [json.loads(c.args[0]) for c in proc.stdin.write.call_args_list]
        self.assertEqual([r["method"] for r in requests], [
            "initialize", "initialized", "skills/list", "skills/config/write", "skills/list",
        ])
        self.assertEqual(requests[3]["params"], {"path": str(self.demo), "enabled": False})
        self.assertTrue(requests[-1]["params"]["forceReload"])
        self.assertTrue(self.demo.exists())
        proc.stdin.close.assert_called_once()

    def test_name_rule_is_not_overridden_for_other_sources(self):
        self.config.write_text('[[skills.config]]\nname = "demo"\nenabled = false\n')
        proc = self.cli({"id": 1, "result": {"codexHome": str(self.home)}}, self.scan(2, False))
        with self.assertRaises(codex_state.StateError):
            self.state.set_enabled("demo", True)
        self.assertEqual(proc.stdin.write.call_count, 3)

    def test_stale_readback_cannot_be_reported_as_success(self):
        self.cli(
            {"id": 1, "result": {"codexHome": str(self.home)}},
            self.scan(2, False),
            {"id": 3, "result": {"effectiveEnabled": True}},
            self.scan(4, False),
        )
        with self.assertRaises(codex_state.StateError):
            self.state.set_enabled("demo", True)


if __name__ == "__main__":
    unittest.main()
