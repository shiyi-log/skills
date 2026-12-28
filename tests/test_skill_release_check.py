"""用独立技能目录验证发布检查脚本的命令行行为。"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

REPOSITORY = Path(__file__).resolve().parents[1]
CHECKER = REPOSITORY / "skills/skill-release-check/scripts/check_skills.py"
ENTRY = """---
name: example
description: 用于检查技能示例。
metadata:
  short-description: 示例
---

# 示例

正文。
"""
UI = """interface:
  display_name: "示例"
  short_description: "在临时目录中检查单个技能的界面配置和可独立安装的文件"
  default_prompt: "请使用 $example 检查示例。"
"""


class ReleaseCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.skill = self.base / "skills/example"
        self.skill.mkdir(parents=True)
        self.entry = self.skill / "SKILL.md"
        self.entry.write_text(ENTRY, encoding="utf-8")
        self.index = self.base / "README.md"
        self.index.write_text("[示例](skills/example/SKILL.md)", encoding="utf-8")

    def check(self, *args: str, code: int = 0) -> str:
        result = subprocess.run(
            [sys.executable, str(CHECKER), *args],
            cwd=self.base,
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stderr

    def test_current_collection(self) -> None:
        self.check(str(REPOSITORY / "skills"), "--index", str(REPOSITORY / "README.md"), "--require-ui")

    def test_delivery_bundle_and_standalone_merge_install(self) -> None:
        # 按 README 的安装参数复制目录，避免测试依赖开发机已安装的同名技能。
        readme = (REPOSITORY / "README.md").read_text(encoding="utf-8")
        paths = next(
            line.split()[1:] for line in readme.splitlines()
            if line.strip().startswith("--path ") and "skills/pr-merge" in line.split()
        )
        self.assertCountEqual(paths, [
            "skills/implement-and-commit", "skills/pr-to-release",
            "skills/pr-merge", "skills/remote-branch-sync",
        ])
        install = self.base / "installed"
        for path in paths:
            shutil.copytree(REPOSITORY / path, install / Path(path).name)
        self.check(str(install), "--require-ui")
        release = install / "pr-to-release"
        merge = install / "pr-merge"
        self.assertIn("`../pr-merge/SKILL.md`", (release / "SKILL.md").read_text(encoding="utf-8"))
        self.assertTrue((release / "../pr-merge/SKILL.md").samefile(merge / "SKILL.md"))
        self.assertTrue((install / "remote-branch-sync/references/sync-report.md").is_file())
        standalone = self.base / "standalone/pr-merge"
        shutil.copytree(merge, standalone)
        self.check(str(standalone), "--require-ui")

    def test_merge_description_preserves_pr_number_and_authorization(self) -> None:
        entry = (REPOSITORY / "skills/pr-merge/SKILL.md").read_text(encoding="utf-8")
        description = yaml.safe_load(entry.split("---", 2)[1])["description"]
        self.assertIn("把 PR #123 合并", description)
        self.assertTrue(description.endswith("Review-only or status-only requests do not authorize merging."))

    def test_standalone_merge_preflight_covers_automation_and_runner_trust(self) -> None:
        installed = self.base / "standalone/pr-merge"
        shutil.copytree(REPOSITORY / "skills/pr-merge", installed)
        self.assertEqual(list(installed.parent.iterdir()), [installed])
        text = (installed / "SKILL.md").read_text(encoding="utf-8")
        preflight = text.split("### Preflight for every merge", 1)[1].split("When available", 1)[0]
        for condition in (
            "both repositories' workflows and external automation",
            "Stop before causing any side effect outside the authorized scope",
            "candidate origin and trust",
            "effective token permissions",
            "secret access",
            "isolation of mounts and network",
            "required approvals",
            "Never run untrusted code on a privileged runner",
            "inspect read-only and report the blocker",
        ):
            with self.subTest(condition=condition):
                self.assertIn(condition, preflight)

    def test_optional_interface_and_metadata(self) -> None:
        self.check("skills/example")
        self.assertIn("openai.yaml", self.check("skills", "--require-ui", code=1))

    def test_ui_name_must_match_exactly(self) -> None:
        ui = self.skill / "agents/openai.yaml"
        ui.parent.mkdir()
        ui.write_text(UI, encoding="utf-8")
        self.check("skills", "--require-ui")
        ui.write_text(UI.replace("$example", "$example-plus"), encoding="utf-8")
        self.assertIn("default_prompt", self.check("skills", code=1))

    def test_invalid_entry(self) -> None:
        for text in (
            ENTRY.replace("example", "other"),
            ENTRY.replace("example", "[unfinished"),
            ENTRY.replace("用于检查技能示例。", "null"),
            ENTRY.split("# 示例")[0],
            "无文件头",
        ):
            with self.subTest(text=text):
                self.entry.write_text(text, encoding="utf-8")
                self.check("skills", code=1)

    def test_duplicate_yaml_keys(self) -> None:
        self.entry.write_text(ENTRY.replace("name:", "name: other\nname:"), encoding="utf-8")
        self.assertIn("重复字段", self.check("skills", code=1))
        self.entry.write_text(ENTRY, encoding="utf-8")
        ui = self.skill / "agents/openai.yaml"
        ui.parent.mkdir()
        ui.write_text(UI + '  display_name: "另一名称"\n', encoding="utf-8")
        self.assertIn("重复字段", self.check("skills", code=1))

    def test_unfinished_template(self) -> None:
        for text in (
            ENTRY.replace("用于检查技能示例。", '"[TODO: 添加技能说明]"'),
            ENTRY.replace("正文。", "[TODO: 补充执行说明]"),
        ):
            self.entry.write_text(text, encoding="utf-8")
            self.assertIn("占位", self.check("skills", code=1))
        self.entry.write_text(ENTRY + "\n```md\n[TODO: 示例]\n```\n", encoding="utf-8")
        self.check("skills")

    def test_icon_needs_to_be_installed(self) -> None:
        ui = self.skill / "agents/openai.yaml"
        ui.parent.mkdir()
        ui.write_text(UI + '  icon_small: "./assets/icon.svg"\n', encoding="utf-8")
        self.assertIn("icon_small", self.check("skills", code=1))
        (self.skill / "assets").mkdir()
        (self.skill / "assets/icon.svg").write_text("<svg/>", encoding="utf-8")
        self.check("skills")

    def test_relative_link_inside_skill(self) -> None:
        doc = self.skill / "示例 内容.md"
        doc.write_text("# 内容", encoding="utf-8")
        self.entry.write_text(
            ENTRY + "\n[例子](示例%20内容.md#内容)\n\n```md\n[仅作演示](不存在.md)\n```\n", encoding="utf-8"
        )
        self.check("skills")
        doc.unlink()
        self.assertIn(f"SKILL.md 第 {len(ENTRY.splitlines()) + 2} 行", self.check("skills", code=1))

    def test_reference_must_ship_with_skill(self) -> None:
        self.entry.write_text(ENTRY + "\n[依赖仓库](../../README.md)", encoding="utf-8")
        self.check("skills", code=1)

    def test_machine_local_links_are_not_portable_even_if_the_target_exists(self) -> None:
        guide = self.skill / "guide.md"
        guide.write_text("# 使用指南", encoding="utf-8")
        for url in (guide.as_posix(), guide.as_posix().replace("/", "%2F"), guide.as_uri(), "C:/docs/guide.md"):
            with self.subTest(url=url):
                self.entry.write_text(ENTRY + f"\n[指南]({url})", encoding="utf-8")
                self.assertIn("相对路径", self.check("skills", code=1))
        self.entry.write_text(ENTRY + "\n[指南](guide.md)\n\n[外部](//example.org/docs)\n", encoding="utf-8")
        self.check("skills")

    def test_index_requires_portable_links(self) -> None:
        self.index.write_text(f"[示例]({self.entry.as_posix()})", encoding="utf-8")
        self.assertIn("相对路径", self.check("skills", "--index", "README.md", code=1))

    def test_missing_image_in_reference(self) -> None:
        (self.skill / "guide.md").write_text("![图片](missing.png)", encoding="utf-8")
        self.assertIn("guide.md", self.check("skills", code=1))

    def test_index_requires_actual_links(self) -> None:
        self.check("skills", "--index", "README.md")
        self.index.write_text("`[示例](skills/example/SKILL.md)`", encoding="utf-8")
        self.assertIn("example", self.check("skills", "--index", "README.md", code=1))
        self.index.write_text("![示例](skills/example/SKILL.md)", encoding="utf-8")
        self.assertIn("example", self.check("skills", "--index", "README.md", code=1))

    def test_missing_skill_entry(self) -> None:
        (self.skill.parent / "not-ready").mkdir()
        self.assertIn("not-ready", self.check("skills", code=1))

    def test_symlink_is_not_portable(self) -> None:
        try:
            (self.skill / "external.md").symlink_to(self.index)
        except OSError as exc:
            self.skipTest(str(exc))
        self.check("skills", code=1)

    def test_empty_collection(self) -> None:
        (self.base / "empty").mkdir()
        self.check("empty", code=2)
