"""在隔离的本地 Git 仓库中从提交试打包，再按控制台的读取流程核实成品。"""

from copy import copy
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), str(ROOT / "tests"), *sys.path]):
    from console.distribution import baseline
    from test_branch_sync_git import isolated_git_env
    from tools import delivery, package_release


class PackageReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.output = self.root / "output"
        (self.root / "empty-template").mkdir()
        # 在隔离 HOME 前找出 Git 本体，兼容按用户目录寻找 Git 的 Mac 启动器。
        env = isolated_git_env(self.root, os.environ)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(package_release, "REPO", self.repo))
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Package Test")
        self.git("config", "user.email", "package@example.invalid")

        self.skills = {
            "skills/demo/SKILL.md": b"---\nname: demo\ndescription: sample\n---\n",
            "skills/demo/scripts/run.sh": b"#!/bin/sh\nexit 0\n",
            "skills/demo/agents/openai.yaml": b"interface: {}\n",
            "skills/demo/references/deep/notes.md": b"# Nested reference\n",
        }
        self.runtime = {
            "README.md": self.readme("v1.2.3"),
            "LICENSE": b"License",
            "启动技能控制台.command": b"#!/bin/zsh\n",
            "console/README.md": b"Console",
            "console/LICENSE-lucide.txt": b"License",
            "console/requirements.txt": b"PyYAML\n",
            "console/server.py": b"# server\n",
            "console/launch.py": b"# launcher\n",
            "console/static/app.js": b"// app\n",
            "console/static/index.html": b"<html></html>",
            "console/static/style.css": b"body{}",
            "console/static/logo.svg": b"<svg/>",
        }
        excluded = {
            "console/tests/test_server.py": b"# tests",
            "console/.venv/bin/python": b"local",
            "console/.workspace.py": b"local",
            "console/static/.local.js": b"local",
            "console/static/tests/test.js": b"test",
            "console/static/local.png": b"unlisted image",
            "console/static/local.json": b"{}",
            "tools/example.py": b"# helper",
        }
        for path, content in {**self.skills, **self.runtime, **excluded}.items():
            file = self.repo / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)
            file.chmod(0o644)
        self.git("add", ".")
        self.git("update-index", "--chmod=+x", "启动技能控制台.command", "skills/demo/scripts/run.sh")
        self.git("commit", "-m", "建立打包基线")
        self.sha = self.git("rev-parse", "HEAD")
        self.git("tag", "-a", "v1.2.3", "-m", "正式版")

    def git(self, *args):
        return subprocess.check_output(
            ["git", *args], cwd=self.repo, text=True, stderr=subprocess.PIPE, timeout=15
        ).strip()

    @staticmethod
    def readme(version, count=1):
        return f"# 技能集\n\n`{version}` 收录了 {count} 个技能。\n".encode()

    def commit_version(self, version, count=1):
        self.runtime["README.md"] = self.readme(version, count)
        (self.repo / "README.md").write_bytes(self.runtime["README.md"])
        self.git("add", "README.md")
        self.git("commit", "-m", "更新测试版本")
        self.sha = self.git("rev-parse", "HEAD")

    def check_package(self, ref, version):
        target = package_release.build(ref, self.output)
        self.assertEqual(target, self.output / f"skills-{version}.zip")
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        self.assertEqual((self.output / "SHA256SUMS").read_bytes(), f"{digest}  {target.name}\n".encode())
        self.assertEqual(set(self.output.iterdir()), {target, self.output / "SHA256SUMS"})
        delivery.verify_files(version, self.sha, {p.name: p.read_bytes() for p in self.output.iterdir()},
                              new_build=True)
        prefix = f"skills-{version}/"
        expected = {**self.runtime, **self.skills}
        modes = {p: 0o755 if p.endswith("/run.sh") else 0o644 for p in self.skills}
        with zipfile.ZipFile(target) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.comment, self.sha.encode())
            self.assertCountEqual(
                [m.filename for m in archive.infolist() if not m.is_dir()],
                [prefix + p for p in (*expected, "RELEASE.json")],
            )
            self.assertEqual(json.loads(archive.read(prefix + "RELEASE.json")), {
                "version": version, "commit": self.sha, "modes": modes,
                "files": {p: hashlib.sha256(content).hexdigest() for p, content in self.skills.items()},
            })
            for path, content in expected.items():
                self.assertEqual(archive.read(prefix + path), content)
                mode = archive.getinfo(prefix + path).external_attr >> 16
                self.assertEqual(bool(mode & stat.S_IXUSR), path in ("启动技能控制台.command", "skills/demo/scripts/run.sh"))
            archive.extractall(self.root / "unpacked")

        bundle = self.root / "unpacked" / prefix
        # 模拟不会保留 Unix 执行位的解压程序，基准必须使用清单中的原始权限。
        for path in self.skills:
            (bundle / path).chmod(0o600)
        with baseline(bundle) as (skills, actual):
            self.assertEqual(actual, version)
            for path, content in self.skills.items():
                file = skills / path.removeprefix("skills/")
                self.assertEqual(file.read_bytes(), content)
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), modes[path])

    def test_annotated_tag_ignores_later_commits_dirty_files_and_untracked_files(self):
        self.assertNotEqual(self.git("rev-parse", "v1.2.3"), self.sha)
        (self.repo / "skills/demo/SKILL.md").write_bytes(b"later commit")
        self.git("add", "skills/demo/SKILL.md")
        self.git("commit", "-m", "模拟标签后续改动")
        (self.repo / "console/server.py").write_bytes(b"dirty")
        (self.repo / "skills/demo/local.log").write_bytes(b"untracked")
        (self.repo / "console/static/local.js").write_bytes(b"untracked")
        self.check_package("refs/tags/v1.2.3", "v1.2.3")

    def test_beta_from_commit_is_a_usable_unpacked_baseline(self):
        self.commit_version("v1.2.4-beta.12")
        self.check_package(self.sha, "v1.2.4-beta.12")

    def test_transport_verifies_release_bytes_before_upload(self):
        with patch.object(sys, "path", [str(ROOT / ".github/actions/s3-artifact"), *sys.path]):
            import transfer
        package_release.build(self.sha, self.output)
        with patch.dict(os.environ, GITHUB_SHA=self.sha):
            payload = transfer.release_payload(self.output)
            self.assertEqual(set(payload), {"skills-v1.2.3.zip", "SHA256SUMS"})
            for name, data in payload.items():
                self.assertEqual(data, (self.output / name).read_bytes())
            (self.output / "SHA256SUMS").write_bytes(b"invalid")
            with self.assertRaisesRegex(ValueError, "SHA256SUMS"):
                transfer.release_payload(self.output)

    def test_existing_archive_or_checksum_blocks_all_output(self):
        for name in ("skills-v1.2.3.zip", "SHA256SUMS"):
            with self.subTest(name=name), tempfile.TemporaryDirectory(dir=self.root) as tmp:
                artifact = Path(tmp) / name
                artifact.write_bytes(b"existing")
                with self.assertRaises(FileExistsError):
                    package_release.build("HEAD", Path(tmp))
                self.assertEqual(artifact.read_bytes(), b"existing")
                self.assertEqual(list(Path(tmp).iterdir()), [artifact])

    def test_rejected_versions_and_incorrect_counts_leave_no_artifacts(self):
        for version, count in (("v1.2.4-beta.0", 1), ("v1.2.4-beta", 1), ("v1.2.4", 2)):
            with self.subTest(version=version):
                self.commit_version(version, count)
                with self.assertRaises(ValueError):
                    package_release.build("HEAD", self.output)
                self.assertEqual(list(self.output.glob("*")), [])

    def test_non_executable_launcher_leaves_no_artifacts(self):
        self.git("update-index", "--chmod=-x", "启动技能控制台.command")
        self.git("commit", "-m", "去掉启动器执行位")
        with self.assertRaisesRegex(ValueError, "可执行权限"):
            package_release.build("HEAD", self.output)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_incomplete_or_changed_runtime_stops_publish_before_tag(self):
        original = package_release.build(self.sha, self.output)
        received = self.root / "received"
        received.mkdir()
        source = Mock()
        source.release.return_value = None
        self.enterContext(patch.dict(os.environ, dict(
            VERSION="v1.2.3", COMMIT=self.sha, TITLE="测试", NOTES="测试说明",
            GITHUB_EVENT_NAME="workflow_dispatch",
        )))
        self.enterContext(patch.object(sys, "argv", ["delivery", "publish", str(received)]))
        self.enterContext(patch.object(delivery, "context", return_value=source))
        self.enterContext(patch.object(delivery, "preflight", return_value=None))
        with zipfile.ZipFile(original) as src:
            for action, path in (("drop", package_release.LAUNCHER), ("drop", "console/server.py"),
                                 ("drop", "console/static/style.css"), ("chmod", package_release.LAUNCHER),
                                 ("change", "console/server.py")):
                with self.subTest(action=action, path=path):
                    target = received / original.name
                    with zipfile.ZipFile(target, "w") as dest:
                        dest.comment = src.comment
                        for entry in src.infolist():
                            member = copy(entry)
                            data = src.read(entry)
                            if member.filename == "skills-v1.2.3/" + path:
                                if action == "drop":
                                    continue
                                if action == "chmod":
                                    member.external_attr = 0o100644 << 16
                                if action == "change":
                                    data = b"changed"
                            dest.writestr(member, data)
                    digest = hashlib.sha256(target.read_bytes()).hexdigest()
                    (received / "SHA256SUMS").write_text(f"{digest}  {target.name}\n")
                    with self.assertRaisesRegex(ValueError, "ZIP .*不符"):
                        delivery.main()
                    source.ref.assert_not_called()
                    source.push.assert_not_called()
                    source.api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
