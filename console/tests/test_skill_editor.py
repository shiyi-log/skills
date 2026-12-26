"""在临时目录验证技能创建、正文编辑与失败保护。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

try:
    from console.skill_editor import create_skill, edit_skill
    from console.skill_store import SkillError, SkillStore
except ModuleNotFoundError:
    from skill_editor import create_skill, edit_skill
    from skill_store import SkillError, SkillStore


class SkillEditorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "skills"
        self.root.mkdir()
        self.store = SkillStore(self.home, self.home / "release")
        self.folder = self.root / "sample-1"
        self.entry = self.folder / "SKILL.md"

    def create(self, **updates):
        fields = dict(skill_id="sample-1", title="PR #1", description="检查 PR #1: 仅查看", body="# 查看")
        return create_skill(self.store, **(fields | updates))

    def test_create_usable_metadata_and_refuse_collision(self):
        self.assertEqual(self.create(), {"id": "sample-1"})
        data = self.store.detail("sample-1")
        self.assertEqual(data["issues"], [])
        self.assertEqual(data["title"], "PR #1")
        self.assertEqual(data["description"], "检查 PR #1: 仅查看")
        self.assertEqual(data["body"], "# 查看")
        self.assertIn("$sample-1 ", data["prompt"])
        with self.assertRaises(SkillError):
            self.create(body="不要覆盖")
        self.assertEqual(data["revision"], self.store.detail("sample-1")["revision"])

    def test_invalid_fields_never_create_a_directory(self):
        invalid = {
            "skill_id": ["../a", ".system", "a/b", "-x", "a--b", "No", "a" * 65, [], None],
            "title": ["", "\n", "hi\x00", "a" * 65],
            "description": [" ", "a\nb", "<tag>", "[TODO: 示例]", "a" * 1025],
            "body": ["\r\n", "a\x00b", "\udfff", "文" * 90000],
        }
        for field, cases in invalid.items():
            for value in cases:
                with self.subTest(field=field), self.assertRaises(SkillError):
                    self.create(**{field: value})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_edit_preserves_header_resources_and_backup(self):
        self.create()
        header = b'\xef\xbb\xbf---\r\nname: sample-1\r\ndescription: "PR #1"\r\n# untouched\r\n---\r\n'
        self.entry.write_bytes(header + b"\r\nold\r\n")
        note = self.folder / "note.txt"
        note.write_bytes(b"also backed up")
        revision = self.store.detail("sample-1")["revision"]
        result = edit_skill(self.store, "sample-1", revision, "# New\n\nResult")
        self.assertEqual(self.entry.read_bytes(), header + b"\r\n# New\r\n\r\nResult\r\n")
        self.assertEqual(note.read_bytes(), b"also backed up")
        self.assertEqual(self.store.backups()[0]["kind"], "auto")
        diff = self.store.compare("sample-1", result["backup"])
        self.assertEqual(diff["sourceRevision"], revision)
        self.assertEqual([item["path"] for item in diff["files"]], ["SKILL.md"])
        self.assertNotEqual(diff["revision"], revision)

    def test_refuse_invalid_header_and_nonexistent_skills(self):
        self.create()
        for raw in (b"---\nno-end", b"---\nname: other\n---\nold", b"---\nname: [\n---\nold"):
            self.entry.write_bytes(raw)
            rev = self.store.detail("sample-1")["revision"]
            with self.assertRaises(SkillError):
                edit_skill(self.store, "sample-1", rev, "new")
            self.assertEqual(self.entry.read_bytes(), raw)
        for skill_id in ("../sample-1", ".system", "missing"):
            with self.assertRaises(SkillError):
                edit_skill(self.store, skill_id, rev, "new")
        self.assertEqual(self.store.backups(), [])

    def test_stale_revision_or_change_during_backup_blocks_edit(self):
        self.create()
        rev = self.store.detail("sample-1")["revision"]
        original = self.entry.read_bytes()
        note = self.folder / "note.txt"
        note.write_bytes(b"other edit")
        with self.assertRaises(SkillError):
            edit_skill(self.store, "sample-1", rev, "new")
        self.assertEqual(self.store.backups(), [])
        current = self.store.detail("sample-1")["revision"]
        save = self.store._save

        def race(*args):
            result = save(*args)
            note.write_bytes(b"newer edit")
            return result

        with patch.object(self.store, "_save", race), self.assertRaises(SkillError):
            edit_skill(self.store, "sample-1", current, "new")
        self.assertEqual(self.entry.read_bytes(), original)
        self.assertEqual(note.read_bytes(), b"newer edit")

    def test_symlinks_do_not_redirect_creation_or_edit(self):
        outside = self.home / "outside"
        outside.mkdir()
        self.folder.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(SkillError):
            self.create()
        self.assertEqual(list(outside.iterdir()), [])
        self.folder.unlink()
        self.create()
        rev = self.store.detail("sample-1")["revision"]
        other = outside / "protected"
        other.write_bytes(self.entry.read_bytes())
        self.entry.unlink()
        self.entry.symlink_to(other)
        with self.assertRaises(SkillError):
            edit_skill(self.store, "sample-1", rev, "new")
        self.assertTrue(self.entry.is_symlink())
        self.assertEqual(yaml.safe_load(other.read_text().split("---", 2)[1])["name"], "sample-1")

    def test_failed_write_has_no_partial_effect(self):
        self.create()
        before = self.store.detail("sample-1")
        with patch("os.replace", side_effect=OSError("interrupted")), self.assertRaises(SkillError):
            edit_skill(self.store, "sample-1", before["revision"], "new")
        self.assertEqual(self.store.detail("sample-1"), before)
        self.assertEqual(list(self.root.iterdir()), [self.folder])


if __name__ == "__main__":
    unittest.main()
