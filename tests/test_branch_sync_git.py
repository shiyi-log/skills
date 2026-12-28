"""用本地临时 Git 仓库验证同步命令和授权表，禁止网络协议。"""

import os
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path


SYNC = Path(__file__).resolve().parents[1] / "skills/remote-branch-sync/SKILL.md"


def isolated_git_env(root: Path, source: Mapping[str, str]) -> dict[str, str]:
    env = {k: v for k, v in source.items() if not k.startswith("GIT_")}
    env.update(
        XDG_CONFIG_HOME=str(root),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_ALLOW_PROTOCOL="file",
        GIT_TEMPLATE_DIR=str(root / "empty-template"),
    )
    # 某些 Git 启动脚本按 HOME 定位程序。切换 HOME 前先找出真实命令及同版本的传输工具。
    core = subprocess.check_output(
        ["git", "--exec-path"], cwd=root, env=env, text=True, timeout=15
    ).strip()
    if Path(core).is_absolute() and Path(core).is_dir():
        env["GIT_EXEC_PATH"] = core
        env["PATH"] = core + os.pathsep + env.get("PATH", os.defpath)
    env["HOME"] = str(root)
    return env


class BranchSyncGitTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "local"
        self.repo.mkdir()
        # 隔离调用方的 Git 路径、配置、钩子和身份，只允许本地文件传输。
        self.env = isolated_git_env(self.root, os.environ)
        (self.root / "empty-template").mkdir()
        self.git("init", "-b", "main")
        self.git("config", "user.name", "Sync Test")
        self.git("config", "user.email", "sync@example.invalid")
        (self.repo / ".gitignore").write_text(".env\n", encoding="utf-8")
        self.git("add", ".gitignore")
        self.git("commit", "-m", "建立本地基线")
        self.base = self.git("rev-parse", "HEAD")

    def git(self, *args: str, expect_failure: bool = False) -> str:
        result = subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, text=True, capture_output=True, timeout=15
        )
        if expect_failure:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def incoming(self, path: str) -> str:
        self.git("switch", "-c", "incoming")
        (self.repo / path).write_text("incoming\n", encoding="utf-8")
        self.git("add", "-f", "--", path)
        self.git("commit", "-m", "上游开始跟踪文件")
        target = self.git("rev-parse", "HEAD")
        self.git("switch", "main")
        return target

    @unittest.skipUnless(os.name == "posix", "模拟依赖 HOME 的 POSIX 启动脚本")
    def test_git_wrapper_is_resolved_before_home_is_isolated(self) -> None:
        home = self.root / "launcher-home"
        home.mkdir()
        wrapper = home / "git"
        wrapper.write_text(
            '#!/bin/sh\ntest -f "$HOME/exec-path" || exit 126\ncat "$HOME/exec-path"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        core = home / "libexec"
        core.mkdir()
        (core / "git").symlink_to(shutil.which("git", path=self.env["PATH"]))
        (home / "exec-path").write_text(str(core), encoding="utf-8")
        source = dict(os.environ, HOME=str(home), PATH=str(home) + os.pathsep + os.environ["PATH"])
        source.update(GIT_DIR="/unused", GIT_EXEC_PATH="/unused", GIT_ALLOW_PROTOCOL="https")
        self.env = isolated_git_env(self.root, source)
        self.assertEqual(self.env["HOME"], str(self.root))
        self.assertNotIn("GIT_DIR", self.env)
        self.assertEqual(self.env["GIT_ALLOW_PROTOCOL"], "file")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_ignored_file_blocks_fast_forward_without_data_loss(self) -> None:
        target = self.incoming(".env")
        local = self.repo / ".env"
        local.write_bytes(b"local only\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.git("merge", "--ff-only", "--no-overwrite-ignore", target, expect_failure=True)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git("write-tree"), self.git("rev-parse", "HEAD^{tree}"))
        self.assertEqual(local.read_bytes(), b"local only\n")

    def test_unrelated_ignored_file_allows_fast_forward(self) -> None:
        target = self.incoming("tracked.txt")
        local = self.repo / ".env"
        local.write_bytes(b"keep me")
        self.git("merge", "--ff-only", "--no-overwrite-ignore", target)
        self.assertEqual(self.git("rev-parse", "HEAD"), target)
        self.assertEqual(local.read_bytes(), b"keep me")

    def test_push_updates_only_main_even_when_follow_tags_is_enabled(self) -> None:
        remote = str(self.root / "personal.git")
        self.git("init", "--bare", "-b", "main", remote)
        self.git("push", remote, "main")
        target = self.incoming("tracked.txt")
        self.git("tag", "-a", "local-only", "-m", "本地附注标签", target)
        self.git("config", "push.followTags", "true")
        refspec = f"{target}:refs/heads/main"
        # 对照组只预演，验证默认推送确实会附带这个标签。
        preview = self.git("push", "--dry-run", "--porcelain", remote, refspec)
        self.assertIn("refs/tags/local-only", preview)
        self.git("push", "--no-follow-tags", remote, refspec)
        self.assertEqual(self.git("ls-remote", "--refs", remote), f"{target}\trefs/heads/main")
        self.assertEqual(self.git("rev-parse", "local-only^{}"), target)

    def test_personal_feature_push_keeps_both_main_branches_and_tags_untouched(self) -> None:
        # 个人 main 落后组织一个提交，功能分支必须从组织基线开始。
        personal = str(self.root / "personal.git")
        organization = str(self.root / "organization.git")
        for remote in (personal, organization):
            self.git("init", "--bare", "-b", "main", remote)
        self.git("push", personal, "main")
        upstream = self.incoming("upstream.txt")
        self.git("push", organization, f"{upstream}:refs/heads/main")
        self.git("fetch", "--no-tags", organization, "refs/heads/main")
        baseline = self.git("rev-parse", "FETCH_HEAD")
        self.assertEqual(baseline, upstream)
        self.git("merge", "--ff-only", "--no-overwrite-ignore", baseline)
        self.git("switch", "-c", "feature/export")
        self.git("commit", "--allow-empty", "-m", "功能候选")
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.git("rev-parse", "HEAD^"), upstream)
        self.git("tag", "-a", "private-tag", "-m", "仅保留在本地")
        self.git("config", "push.followTags", "true")
        self.git("push", "--no-follow-tags", personal, f"{head}:refs/heads/feature/export")
        self.assertCountEqual(
            self.git("ls-remote", "--refs", personal).splitlines(),
            [f"{self.base}\trefs/heads/main", f"{head}\trefs/heads/feature/export"],
        )
        self.assertEqual(self.git("ls-remote", "--refs", organization), f"{upstream}\trefs/heads/main")
        self.assertEqual(self.git("rev-parse", "main"), upstream)

    def test_tag_fetch_keeps_conflicting_annotated_tag_on_the_same_commit(self) -> None:
        # 两个附注对象指向同一提交，不能只比较剥离后的 SHA。
        remote = str(self.root / "organization.git")
        self.git("init", "--bare", "-b", "main", remote)
        self.git("push", remote, "main")
        self.git("--git-dir", remote, "-c", "user.name=Org", "-c", "user.email=org@example.invalid",
                 "tag", "-a", "v1.0.0", "-m", "组织标签", self.base)
        self.git("tag", "-a", "v1.0.0", "-m", "不同的本地附注", self.base)
        ref = "refs/tags/v1.0.0"
        original = self.git("rev-parse", ref)
        self.assertNotEqual(original, self.git("--git-dir", remote, "rev-parse", ref))
        self.assertEqual(self.git("rev-parse", ref + "^{}"), self.git("--git-dir", remote, "rev-parse", ref + "^{}"))
        self.git("fetch", "--no-tags", remote, "refs/tags/*:refs/tags/*", expect_failure=True)
        self.assertEqual(self.git("rev-parse", ref), original)

    def test_merge_sync_uses_the_authorized_develop_branch_instead_of_origin_main(self) -> None:
        # 两个远端的 main 都停在旧基线，只有目标仓库的 develop 包含合并结果。
        self.git("init", "--bare", "-b", "main", str(self.root / "service.git"))
        self.git("remote", "add", "service", str(self.root / "service.git"))
        self.git("push", "service", "main")
        merged = self.incoming("merged.txt")
        self.git("push", "service", f"{merged}:refs/heads/develop")
        self.git("init", "--bare", "-b", "main", str(self.root / "personal.git"))
        self.git("remote", "add", "origin", str(self.root / "personal.git"))
        self.git("push", "origin", "main")
        self.git("switch", "-c", "develop")
        self.git("fetch", "--no-tags", "service", "refs/heads/develop")
        tip = self.git("rev-parse", "FETCH_HEAD")
        self.assertEqual(tip, merged)
        self.git("merge", "--ff-only", "--no-overwrite-ignore", tip)
        self.assertEqual(self.git("rev-parse", "develop"), merged)
        for ref in ("main", "origin/main", "service/main"):
            self.assertEqual(self.git("rev-parse", ref), self.base)

    def test_merge_target_authorization_matrix(self) -> None:
        # 技能以文档表格定义授权，使用真实提交图选择对应行，不执行文档中的任意文本。
        text = SYNC.read_text(encoding="utf-8")
        header = "| 组织 main 与 M 的关系 | 仅同步到 M | 跟随组织最新 main |"
        self.assertIn(header, text)
        table = text.split(header, 1)[1].strip().split("\n\n", 1)[0]
        rows = [
            tuple(cell.strip() for cell in line.strip("|").split("|"))
            for line in table.splitlines()[1:]
        ]
        self.assertEqual(len(rows), 3)
        policy = {relation: (fixed, latest) for relation, fixed, latest in rows}
        merged = self.incoming("tracked.txt")
        self.git("switch", "incoming")
        self.git("commit", "--allow-empty", "-m", "合并后组织继续推进")
        newer = self.git("rev-parse", "HEAD")
        for tip, expected in (
            (merged, ("继续核验", "继续核验")),
            (newer, ("停止", "继续核验")),
            (self.base, ("停止", "停止")),
        ):
            with self.subTest(tip=tip):
                if tip == merged:
                    relation = "O = M"
                elif self.git("merge-base", merged, tip) == merged:
                    relation = "O 是 M 的后继"
                else:
                    relation = "O 不包含 M 或关系未知"
                self.assertEqual(policy[relation], expected)


if __name__ == "__main__":
    unittest.main()
