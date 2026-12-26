"""检查解压目录的版本来源、文件校验及工作区隔离。"""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import distribution


class DistributionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "unpacked"
        self.skill = self.repo / "skills/demo/SKILL.md"
        self.skill.parent.mkdir(parents=True)
        self.skill.write_bytes(b"original")
        self.manifest = self.repo / "RELEASE.json"
        self.write_manifest()

    def write_manifest(self, path="skills/demo/SKILL.md"):
        data = {"version": "v0.5.0", "commit": "a" * 40,
                "files": {path: hashlib.sha256(b"original").hexdigest()}}
        self.manifest.write_text(json.dumps(data), encoding="utf-8")

    def test_zip_baseline_is_frozen_and_ignores_unlisted_files(self):
        (self.skill.parent / "extra").write_text("local")
        with patch.object(distribution, "_git", side_effect=AssertionError):
            with distribution.baseline(self.repo) as (root, version):
                self.assertEqual(version, "v0.5.0")
                self.skill.write_bytes(b"changed after loading")
                self.assertEqual((root / "demo/SKILL.md").read_bytes(), b"original")
                self.assertFalse((root / "demo/extra").exists())
        self.assertFalse(root.exists())

    def test_broken_manifest_never_falls_back_to_git_or_local_files(self):
        self.skill.write_bytes(b"changed before loading")
        with patch.object(distribution, "_git", side_effect=AssertionError):
            for case in ("changed", "link", "traversal", "missing", "corrupt"):
                with self.subTest(case=case):
                    if case == "link":
                        self.skill.unlink()
                        other = self.repo / "other"
                        other.write_bytes(b"original")
                        self.skill.symlink_to(other)
                    if case == "traversal":
                        self.write_manifest("skills/../SKILL.md")
                    if case == "missing":
                        self.write_manifest("skills/missing/SKILL.md")
                    if case == "corrupt":
                        self.manifest.write_text("{")
                    with distribution.baseline(self.repo) as (root, version):
                        self.assertEqual(version, "")
                        self.assertFalse(root.exists())

    def test_does_not_inherit_parent_repository(self):
        self.manifest.unlink()
        (self.repo.parent / ".git").mkdir()
        with patch.object(distribution.subprocess, "check_output") as cli:
            with distribution.baseline(self.repo) as (root, version):
                self.assertFalse(root.exists())
                self.assertEqual(version, "")
            cli.assert_not_called()
