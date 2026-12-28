"""用临时用户目录验证技能状态和本地 Codex 协议，不调用真实用户的 CLI。"""

import json
import os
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

    def test_last_matching_rule_wins_across_names_and_paths(self):
        rules = {
            "n": 'name = "demo"\nenabled = false',
            "y": 'name = "demo"\nenabled = true',
            "N": 'path = "skills/demo/SKILL.md"\nenabled = false',
            "Y": f'path = "{self.demo}"\nenabled = true',
        }
        for order in ("nY", "Yn", "yN", "Ny", "ny", "yn", "NY", "YN", "nYNy"):
            with self.subTest(order=order):
                data = "".join(f"[[skills.config]]\n{rules[k]}\n" for k in order)
                self.config.write_text(data)
                self.assertIs(self.state.status()["demo"], order[-1] in "yY")
                self.assertEqual(self.config.read_text(), data)

    def test_home_expansion_uses_user_home_and_relative_paths_use_codex_home(self):
        # 两个目录都存在同名入口，防止把一个不存在的路径误当作路径匹配成功。
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            codex_home = home / "codex-home"
            for base in (home, codex_home):
                entry = base / "skills/demo/SKILL.md"
                entry.parent.mkdir(parents=True)
                entry.write_bytes(self.demo.read_bytes())
            state = codex_state.CodexState(codex_home)
            for path, expected in (
                ("~/codex-home/skills/demo/SKILL.md", False),
                ("~/skills/demo/SKILL.md", True),
                ("skills/demo/SKILL.md", False),
                ("./skills/demo/SKILL.md", False),
                ("skills/demo/../demo/SKILL.md", False),
                (str(home / "skills/demo/SKILL.md"), True),
                (str(codex_home / "skills/demo/SKILL.md"), False),
            ):
                with self.subTest(path=path), patch.dict(os.environ, HOME=str(home), CODEX_HOME=str(codex_home)):
                    state.config.write_text(f'[[skills.config]]\npath = "{path}"\nenabled = false\n')
                    self.assertIs(state.status()["demo"], expected)

    def test_name_rule_compares_the_declared_name_not_the_folder(self):
        self.demo.write_text("---\nname: renamed\ndescription: 示例\n---\n正文")
        self.config.write_text('[[skills.config]]\nname = "demo"\nenabled = false\n')
        self.assertTrue(self.state.status()["demo"])
        self.config.write_text('[[skills.config]]\nname = "renamed"\nenabled = false\n')
        self.assertFalse(self.state.status()["demo"])

    def test_name_rules_preserve_scalar_text_with_or_without_quotes(self):
        for raw, declared in (
            ("on", "on"), ("off", "off"), ("'on'", "on"), ('"off"', "off"),
            ("yes", "yes"), ("no", "no"), ("true", "true"), ("false", "false"),
            ("001", "001"), ('"null"', "null"), ("null", "demo"), ("~", "demo"), ("''", "demo"),
        ):
            with self.subTest(raw=raw):
                self.demo.write_text(f"---\nname: {raw}\ndescription: 示例\n---\n正文")
                self.assertEqual(codex_state._entry_name(self.demo), declared)
                disabled = f'[[skills.config]]\nname = "{declared}"\nenabled = false\n'
                exception = '[[skills.config]]\npath = "skills/demo/SKILL.md"\nenabled = true\n'
                self.config.write_text(disabled)
                self.assertFalse(self.state.status()["demo"])
                self.config.write_text(disabled + exception)
                self.assertTrue(self.state.status()["demo"])

    def test_missing_name_uses_folder_but_invalid_structures_do_not(self):
        self.config.write_text('[[skills.config]]\nname = "demo"\nenabled = false\n')
        self.demo.write_text("---\ndescription: 示例\n---\n正文")
        self.assertFalse(self.state.status()["demo"])
        for header in ("name: [demo]", "name: {key: demo}", "- demo", "name: ["):
            with self.subTest(header=header):
                self.demo.write_text(f"---\n{header}\n---\n正文")
                self.assertIsNone(codex_state._entry_name(self.demo))

    def test_scalar_loader_is_local_to_skill_frontmatter(self):
        self.assertEqual(codex_state.load_frontmatter(b"name: on")["name"], "on")
        self.assertIs(codex_state.yaml.safe_load("flag: on")["flag"], True)
        with self.assertRaises(codex_state.yaml.YAMLError):
            codex_state.load_frontmatter("name: !unknown on")

    def test_header_larger_than_editor_body_limit_obeys_name_and_path_order(self):
        padding = "#" + "a" * (256 * 1024)
        self.demo.write_text(f"---\nname: demo\n{padding}\ndescription: 示例\n---\n正文")
        disabled = '[[skills.config]]\nname = "demo"\nenabled = false\n'
        exception = '[[skills.config]]\npath = "skills/demo/SKILL.md"\nenabled = true\n'
        for rules, expected in ((disabled, False), (disabled + exception, True), (exception + disabled, False)):
            with self.subTest(expected=expected):
                self.config.write_text(rules)
                self.assertIs(self.state.status()["demo"], expected)
        with patch.object(codex_state, "FILE_LIMIT", self.demo.stat().st_size - 1):
            self.assertIsNone(codex_state._entry_name(self.demo))

    def test_explicit_enable_does_not_trigger_a_stale_name_block(self):
        self.config.write_text(
            '[[skills.config]]\nname = "demo"\nenabled = false\n'
            '[[skills.config]]\npath = "skills/demo/SKILL.md"\nenabled = true\n'
        )
        proc = self.cli({"id": 1, "result": {"codexHome": str(self.home)}}, self.scan(2, True))
        self.assertTrue(self.state.set_enabled("demo", True))
        self.assertEqual(proc.stdin.write.call_count, 3)

    def test_preserves_an_explicit_path_exception_that_cli_cannot_restore(self):
        settings = (
            '[[skills.config]]\nname = "demo"\nenabled = false\n'
            '[[skills.config]]\npath = "skills/demo/SKILL.md"\nenabled = true\n'
        )
        self.config.write_text(settings)
        proc = self.cli({"id": 1, "result": {"codexHome": str(self.home)}}, self.scan(2, True))
        with self.assertRaisesRegex(codex_state.StateError, "路径例外"):
            self.state.set_enabled("demo", False)
        self.assertEqual(proc.stdin.write.call_count, 3)
        self.assertEqual(self.config.read_text(), settings)

    def test_later_name_enable_allows_removing_a_path_disablement(self):
        self.config.write_text(
            '[[skills.config]]\nname = "demo"\nenabled = false\n'
            '[[skills.config]]\nname = "demo"\nenabled = true\n'
            '[[skills.config]]\npath = "skills/demo/SKILL.md"\nenabled = false\n'
        )
        proc = self.cli(
            {"id": 1, "result": {"codexHome": str(self.home)}},
            self.scan(2, False),
            {"id": 3, "result": {"effectiveEnabled": True}},
            self.scan(4, True),
        )
        self.assertTrue(self.state.set_enabled("demo", True))
        self.assertEqual(proc.stdin.write.call_count, 5)

    def test_invalid_live_state_is_not_treated_as_enabled(self):
        proc = self.cli({"id": 1, "result": {"codexHome": str(self.home)}}, self.scan(2, "false"))
        with self.assertRaises(codex_state.StateError):
            self.state.set_enabled("demo", True)
        self.assertEqual(proc.stdin.write.call_count, 3)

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
