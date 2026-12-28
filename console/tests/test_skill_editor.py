"""在临时目录验证技能创建、正文编辑与失败保护。"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

try:
    from console import skill_editor, skill_store
    from console.skill_editor import create_skill, edit_skill
    from console.skill_store import SkillError, SkillStore
except ModuleNotFoundError:
    import skill_editor
    import skill_store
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
        with patch.object(skill_editor, "_exchange", side_effect=OSError("interrupted")), self.assertRaises(SkillError):
            edit_skill(self.store, "sample-1", before["revision"], "new")
        self.assertEqual(self.store.detail("sample-1"), before)
        self.assertEqual(list(self.root.iterdir()), [self.folder])

    def test_external_save_during_final_scan_is_not_overwritten(self):
        self.create()
        rev = self.store.detail("sample-1")["revision"]
        original = self.entry.read_bytes()
        external = original + b"another edit\n"
        read = skill_store._read
        scans = 0

        def concurrent_save(fd, name, limit):
            nonlocal scans
            result = read(fd, name, limit)
            # 第二轮读取入口后仍有 agents/openai.yaml 要扫描。
            if name == "SKILL.md" and os.path.samestat(os.fstat(fd), self.folder.stat()):
                scans += 1
                if scans == 2:
                    replacement = self.folder / "external.tmp"
                    replacement.write_bytes(external)
                    replacement.replace(self.entry)
            return result

        with patch.object(skill_store, "_read", concurrent_save), self.assertRaisesRegex(SkillError, "已被修改"):
            edit_skill(self.store, "sample-1", rev, "console edit")
        self.assertEqual(self.entry.read_bytes(), external)
        self.assertEqual(list(self.root.iterdir()), [self.folder])
        saved = self.store.backups()[0]["id"]
        self.assertEqual(self.store.compare("sample-1", saved)["sourceRevision"], rev)

    def test_process_exit_on_both_sides_of_exchange_leaves_valid_entry(self):
        self.create()
        child = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import skill_editor
from skill_store import SkillStore
home = Path(sys.argv[2])
store = SkillStore(home, home / "release")
exchange = skill_editor._exchange
def terminate(fd, slot):
    if sys.argv[3] == "after":
        exchange(fd, slot)
    os._exit(42)
skill_editor._exchange = terminate
skill_editor.edit_skill(store, "sample-1", store.detail("sample-1")["revision"], "new")
"""
        for when, expected in (("before", "# 查看"), ("after", "new")):
            with self.subTest(when=when):
                result = subprocess.run(
                    [sys.executable, "-I", "-B", "-c", child, str(Path(skill_editor.__file__).parent),
                     str(self.home), when],
                    env={**os.environ, "HOME": str(self.home), "CODEX_HOME": str(self.home)}, timeout=20,
                )
                self.assertEqual(result.returncode, 42)
                reopened = SkillStore(self.home, self.home / "release")
                self.assertEqual([row["id"] for row in reopened.list_skills()], ["sample-1"])
                self.assertEqual(reopened.detail("sample-1")["body"], expected)
        self.entry.write_bytes(self.entry.read_bytes() + b"external edit\n")
        reopened = SkillStore(self.home, self.home / "release")
        self.assertTrue(reopened.detail("sample-1")["body"].endswith("external edit"))

    def test_atomic_rollback_restores_intervening_replacement(self):
        self.create()
        rev = self.store.detail("sample-1")["revision"]
        original = self.entry.read_bytes()
        exchange = skill_editor._exchange
        other = self.root / "other"
        other.write_bytes(original + b"external edit")

        def intervene(fd, slot):
            if other.exists():
                other.replace(self.entry)
            exchange(fd, slot)

        with patch.object(skill_editor, "_exchange", intervene), self.assertRaisesRegex(SkillError, "已被修改"):
            edit_skill(self.store, "sample-1", rev, "console edit")
        self.assertEqual(self.entry.read_bytes(), original + b"external edit")
        retained, = self.root.glob(".editing-*/previous")
        self.assertTrue(retained.read_bytes().endswith(b"console edit\n"))

    def test_failed_atomic_rollback_keeps_intervening_replacement(self):
        self.create()
        rev = self.store.detail("sample-1")["revision"]
        exchange = skill_editor._exchange
        other = self.root / "other"
        other.write_bytes(b"external edit")

        def interrupt(fd, slot):
            if not other.exists():
                raise OSError("rollback failed")
            other.replace(self.entry)
            exchange(fd, slot)

        with patch.object(skill_editor, "_exchange", interrupt), self.assertRaisesRegex(SkillError, "previous"):
            edit_skill(self.store, "sample-1", rev, "console edit")
        self.assertTrue(self.entry.read_bytes().endswith(b"console edit\n"))
        recovered, = self.root.glob(".editing-*/previous")
        self.assertEqual(recovered.read_bytes(), b"external edit")
        self.assertEqual((recovered.parent / "proposed").read_bytes(), self.entry.read_bytes())

    def test_newer_write_during_rollback_also_survives(self):
        self.create()
        rev = self.store.detail("sample-1")["revision"]
        exchange = skill_editor._exchange
        replacements = iter((b"first external edit", b"second external edit"))

        def intervene(fd, slot):
            other = self.root / "external.tmp"
            other.write_bytes(next(replacements))
            other.replace(self.entry)
            exchange(fd, slot)

        with patch.object(skill_editor, "_exchange", intervene), self.assertRaisesRegex(SkillError, "previous"):
            edit_skill(self.store, "sample-1", rev, "console edit")
        self.assertEqual(self.entry.read_bytes(), b"first external edit")
        recovered, = self.root.glob(".editing-*/previous")
        self.assertEqual(recovered.read_bytes(), b"second external edit")
        self.assertTrue((recovered.parent / "proposed").read_bytes().endswith(b"console edit\n"))

    def test_chmod_just_before_rollback_preserves_changed_permissions(self):
        self.create()
        self.entry.chmod(0o644)
        rev = self.store.detail("sample-1")["revision"]
        exchange = skill_editor._exchange
        staged = []

        def intervene(fd, slot):
            if not staged:
                # 替换原入口，触发第二次交换。暂存文件随后会成为当前入口。
                staged.append(slot.stat())
                other = self.root / "external.tmp"
                other.write_bytes(b"external edit")
                other.replace(self.entry)
            else:
                # 第一次回读已通过，回滚前只改权限，保留原 inode 和字节。
                self.assertTrue(os.path.samestat(self.entry.stat(), staged[0]))
                self.assertEqual(self.entry.stat().st_mode & 0o777, 0o644)
                self.entry.chmod(0o600)
            exchange(fd, slot)

        with patch.object(skill_editor, "_exchange", intervene), self.assertRaisesRegex(SkillError, "previous"):
            edit_skill(self.store, "sample-1", rev, "console edit")
        self.assertEqual(self.entry.read_bytes(), b"external edit")
        recovered, = self.root.glob(".editing-*/previous")
        self.assertTrue(os.path.samestat(recovered.stat(), staged[0]))
        self.assertEqual(recovered.stat().st_mode & 0o777, 0o600)
        self.assertTrue(recovered.read_bytes().endswith(b"console edit\n"))
        self.assertEqual((recovered.parent / "proposed").read_bytes(), recovered.read_bytes())

    def test_missing_exchange_support_does_not_move_entry(self):
        self.create()
        before = self.store.detail("sample-1")
        with patch("ctypes.CDLL", return_value=object()), self.assertRaisesRegex(SkillError, "不支持原子交换"):
            edit_skill(self.store, "sample-1", before["revision"], "new")
        self.assertEqual(self.store.detail("sample-1"), before)
        self.assertEqual(list(self.root.iterdir()), [self.folder])

    def test_installed_entry_is_verified_against_the_visible_directory(self):
        exchange = skill_editor._exchange
        for change in ("directory", "replace", "in-place", "chmod"):
            with self.subTest(change=change):
                self.create()
                self.entry.chmod(0o644)
                original = self.entry.read_bytes()
                rev = self.store.detail("sample-1")["revision"]
                recovery = []

                def replace_during_install(fd, slot):
                    exchange(fd, slot)
                    recovery.append(slot.parent)
                    if change == "directory":
                        self.folder.rename(self.root / "relocated")
                        self.folder.mkdir()
                    if change == "replace":
                        replacement = self.folder / "alternate"
                        replacement.write_bytes(self.entry.read_bytes())
                        replacement.replace(self.entry)
                    elif change == "chmod":
                        self.entry.chmod(0o600)
                    else:
                        self.entry.write_bytes(b"external edit")

                with patch.object(skill_editor, "_exchange", replace_during_install), self.assertRaisesRegex(SkillError, "已变化"):
                    edit_skill(self.store, "sample-1", rev, "console edit")
                self.assertEqual((recovery[0] / "previous").read_bytes(), original)
                self.assertTrue((recovery[0] / "proposed").read_bytes().endswith(b"console edit\n"))
                if change == "chmod":
                    self.assertEqual(self.entry.stat().st_mode & 0o777, 0o600)
                elif change != "replace":
                    self.assertEqual(self.entry.read_bytes(), b"external edit")
                self.folder.rename(self.root / change)

    def test_late_write_to_open_descriptor_keeps_both_versions(self):
        self.create()
        rev = self.store.detail("sample-1")["revision"]
        exchange = skill_editor._exchange

        def late_write(fd, slot):
            exchange(fd, slot)
            external.write(b"another edit\n")
            external.flush()

        with self.entry.open("ab") as external, patch.object(skill_editor, "_exchange", late_write):
            with self.assertRaisesRegex(SkillError, "previous"):
                edit_skill(self.store, "sample-1", rev, "console edit")
        self.assertTrue(self.entry.read_bytes().endswith(b"console edit\n"))
        recovered, = self.root.glob(".editing-*/previous")
        self.assertTrue(recovered.read_bytes().endswith(b"another edit\n"))

    def test_retained_original_accepts_writes_after_final_check_and_after_return(self):
        self.create()
        rev = self.store.detail("sample-1")["revision"]
        original = self.entry.read_bytes()
        lstat = Path.lstat

        def write_after_check(path):
            checked = lstat(path)
            if path.name == "previous" and os.path.samestat(checked, os.fstat(external.fileno())):
                external.write(b"after check\n")
                external.flush()
            return checked

        with self.entry.open("ab") as external:
            with patch.object(Path, "lstat", write_after_check):
                result = edit_skill(self.store, "sample-1", rev, "console edit")
            self.assertEqual(result["retained"], f"skills/.editing-{result['backup']}/previous")
            retained = self.home / result["retained"]
            self.assertEqual(retained.parent.stat().st_mode & 0o777, 0o700)
            self.assertTrue(os.path.samestat(retained.stat(), os.fstat(external.fileno())))
            self.assertEqual(retained.read_bytes(), original + b"after check\n")
            external.write(b"after return\n")
        self.assertEqual(retained.read_bytes(), original + b"after check\nafter return\n")
        self.assertEqual(self.store.detail("sample-1")["body"], "console edit")
        self.assertEqual([row["id"] for row in self.store.list_skills()], ["sample-1"])
        self.assertEqual(self.store.compare("sample-1", result["backup"])["sourceRevision"], rev)
        self.assertEqual(self.store.backups()[0]["id"], result["backup"])
        self.assertEqual(self.store.backups()[0]["retained"], result["retained"])

    def test_retained_directory_collision_does_not_reuse_existing_directory(self):
        self.create()
        before = self.store.detail("sample-1")
        backup = self.store.backup(["sample-1"])
        work = self.root / f".editing-{backup['id']}"
        work.mkdir()
        with patch.object(self.store, "_save", return_value=backup), self.assertRaises(SkillError):
            edit_skill(self.store, "sample-1", before["revision"], "console edit")
        self.assertEqual(self.store.detail("sample-1"), before)
        self.assertEqual(list(work.iterdir()), [])

    def test_edit_checks_final_size_including_header_line_endings_and_other_files(self):
        self.create()
        self.entry.write_bytes(b"---\r\nname: sample-1\r\ndescription: test\r\n---\r\n\r\nold\r\n")
        original = self.entry.read_bytes()
        rev = self.store.detail("sample-1")["revision"]
        body = "正文\n" * 250
        target = original.replace(b"old", body.strip().replace("\n", "\r\n").encode())
        extra = (self.folder / "agents/openai.yaml").stat().st_size
        for name, limit in (("FILE_LIMIT", len(target)), ("SKILL_LIMIT", len(target) + extra)):
            with self.subTest(name=name), patch.object(skill_store, name, limit - 1):
                with self.assertRaisesRegex(SkillError, "保存后"):
                    edit_skill(self.store, "sample-1", rev, body)
                self.assertEqual(self.entry.read_bytes(), original)
                self.assertEqual(self.store.backups(), [])
        with patch.object(skill_store, "SKILL_LIMIT", len(target) + extra):
            edit_skill(self.store, "sample-1", rev, body)
            self.assertEqual(self.entry.read_bytes(), target)
            self.assertTrue(self.store.detail("sample-1")["revision"])


if __name__ == "__main__":
    unittest.main()
