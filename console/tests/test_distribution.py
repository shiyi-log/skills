"""检查解压目录的版本来源、文件校验及工作区隔离。"""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import distribution
    from skill_store import _snapshot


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

    def test_zip_permissions_come_from_manifest(self):
        data = json.loads(self.manifest.read_text())
        name = "skills/demo/SKILL.md"
        self.skill.chmod(0o600)
        with distribution.baseline(self.repo) as (root, _):
            self.assertEqual((root / "demo/SKILL.md").stat().st_mode & 0o777, 0o644)
        for modes in ({name: 0o755}, {name: 0o644}, {name: 0o777}, {}, {name: "755"}, None):
            data["modes"] = modes
            self.manifest.write_text(json.dumps(data))
            with self.subTest(modes=modes), distribution.baseline(self.repo) as (root, version):
                if modes in ({name: 0o755}, {name: 0o644}):
                    self.assertEqual((root / "demo/SKILL.md").stat().st_mode & 0o777, modes[name])
                else:
                    self.assertEqual(version, "")
                    self.assertFalse(root.exists())

    def test_zip_directory_modes_and_revision_ignore_process_umask(self):
        nested = "skills/demo/scripts/tools/run.sh"
        script = self.repo / nested
        script.parent.mkdir(parents=True)
        script.write_bytes(b"#!/bin/sh\n")
        data = json.loads(self.manifest.read_text())
        data["version"] = "v0.6.0"
        data["files"][nested] = hashlib.sha256(script.read_bytes()).hexdigest()
        data["modes"] = {"skills/demo/SKILL.md": 0o644, nested: 0o755}
        self.manifest.write_text(json.dumps(data))
        revisions = []
        for mask in (0o077, 0o022):
            previous = os.umask(mask)
            try:
                with self.subTest(umask=mask), distribution.baseline(self.repo) as (root, version):
                    self.assertEqual(version, "v0.6.0")
                    for directory in (root, root / "demo", root / "demo/scripts", root / "demo/scripts/tools"):
                        self.assertEqual(directory.stat().st_mode & 0o777, 0o755)
                    self.assertEqual((root / "demo/SKILL.md").stat().st_mode & 0o777, 0o644)
                    self.assertEqual((root / "demo/scripts/tools/run.sh").stat().st_mode & 0o777, 0o755)
                    revisions.append(_snapshot(root / "demo").revision)
            finally:
                os.umask(previous)
        self.assertEqual(len(set(revisions)), 1)

    def test_explicit_beta_bundle_does_not_change_git_baseline_policy(self):
        data = json.loads(self.manifest.read_text())
        data["modes"] = {"skills/demo/SKILL.md": 0o644}
        for tag in ("v0.6.0-beta.1", "v0.6.0-beta.0", "v0.6.0-beta.01", "v0.6.0-rc.1"):
            data["version"] = tag
            self.manifest.write_text(json.dumps(data))
            with self.subTest(tag=tag), distribution.baseline(self.repo) as (_, version):
                self.assertEqual(version, tag if tag == "v0.6.0-beta.1" else "")
            self.assertIsNone(distribution.STABLE.fullmatch(tag))
        self.assertIsNotNone(distribution.STABLE.fullmatch("v0.5.1"))

    def test_only_legacy_bundles_may_omit_permissions(self):
        data = json.loads(self.manifest.read_text())
        for tag in ("v0.5.1", "v0.5.2", "v0.6.0-beta.1"):
            data["version"] = tag
            self.manifest.write_text(json.dumps(data))
            with self.subTest(tag=tag), distribution.baseline(self.repo) as (_, version):
                self.assertEqual(version, tag if tag == "v0.5.1" else "")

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
