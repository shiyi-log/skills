"""交付集成测试。Git 只访问临时裸仓库，GitHub Release 只使用内存副本。"""

from contextlib import chdir, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import call, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), str(ROOT / "tests"), *sys.path]):
    from test_branch_sync_git import isolated_git_env
    from tools import delivery


VERSION = "v1.2.3"
TAG = f"refs/tags/{VERSION}"
SPEC = dict(tag_name=VERSION, name="版本标题", body="原始说明\n第二行", prerelease=False)
AUTHOR = "fixture[bot]"


def artifacts(commit, version=VERSION, *, root_version=None, path="skills/demo/SKILL.md",
              include_manifest=True, mode=0o644):
    name = f"skills-{version}.zip"
    prefix = f"skills-{root_version or version}/"
    content = b"demo"
    manifest = dict(version=version, commit=commit, files={path: hashlib.sha256(content).hexdigest()})
    if mode is not None:
        manifest["modes"] = {path: mode}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.comment = commit.encode()
        entry = zipfile.ZipInfo(prefix + path)
        entry.external_attr = 0o100644 << 16
        archive.writestr(entry, content)
        if include_manifest:
            archive.writestr(prefix + "RELEASE.json", json.dumps(manifest))
    data = output.getvalue()
    return {name: data, "SHA256SUMS": f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()}


class LocalRepository(delivery.Repository):
    """用真实的本地 Git 传输和可模拟响应丢失的内存发布服务。"""

    def __init__(self, url=None):
        self.url = url
        self.name = "local"
        self.token = "local-only"
        self.read_token = self.token
        self.oid = "a" * 40
        self.row = None
        self.files = {}
        self.writes = []
        self.lose_response = None
        self.latest = None

    def ref(self, name):
        return super().ref(name) if self.url else self.oid

    def release(self, version):
        if self.row and self.row["tag_name"] == version:
            return deepcopy(self.row)

    def latest_version(self):
        return self.latest

    def seed(self, spec, files, draft=False):
        self.row = dict(spec, id=17, author={"login": AUTHOR}, draft=draft,
                        published_at=None if draft else "2026-01-01", assets=[],
                        html_url="https://example.invalid/release")
        for name, content in files.items():
            self.add_asset(name, content)

    def add_asset(self, name, content):
        if name in self.files:
            raise AssertionError("不得覆盖已有附件")
        self.files[name] = content
        self.row["assets"].append(dict(id=len(self.files), name=name, size=len(content),
                                       digest="sha256:" + hashlib.sha256(content).hexdigest(),
                                       state="uploaded"))

    def record_write(self, action):
        self.writes.append(action)
        if self.lose_response == action:
            self.lose_response = None
            raise subprocess.TimeoutExpired("local fixture", 1)

    def api(self, path, method="GET", body=None):
        if method == "POST" and path == "/releases" and not self.row and body["draft"]:
            self.seed(body, {}, draft=True)
        elif method == "PATCH" and path == "/releases/17" and self.row["draft"] and not body["draft"]:
            self.row.update(draft=False, published_at="2026-01-01")
            if body["make_latest"] == "true":
                self.latest = self.row["tag_name"]
        else:
            raise AssertionError((method, path, body))
        self.record_write(method)
        return deepcopy(self.row)

    def upload(self, version, file):
        if version != self.row["tag_name"] or not self.row["draft"]:
            raise AssertionError("只能向目标草稿上传")
        self.add_asset(file.name, file.read_bytes())
        self.record_write(file.name)

    def download(self, asset):
        return self.files[asset["name"]]


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.sleep = self.enterContext(patch.object(delivery, "sleep"))
        self.commit = "c" * 40
        self.files = artifacts(self.commit)
        self.repo = LocalRepository()

    def publish(self):
        delivery.publish(self.repo, SPEC, self.files, self.commit, "a" * 40, True, AUTHOR)

    def test_retry_after_lost_response_only_completes_missing_steps(self):
        for failure in ("POST", "SHA256SUMS", "PATCH"):
            with self.subTest(failure=failure):
                self.repo = LocalRepository()
                self.repo.lose_response = failure
                self.publish()
                self.publish()
                self.assertEqual(self.repo.writes, ["POST", "SHA256SUMS", f"skills-{VERSION}.zip", "PATCH"])
                self.assertEqual(self.repo.files, self.files)
                self.assertFalse(self.repo.row["draft"])
                self.assertEqual(self.repo.row["target_commitish"], self.commit)
                self.assertEqual(self.repo.latest, VERSION)
        # POST 和上传会回读后补齐，PATCH 超时直接进入只读核验。
        self.assertEqual(self.sleep.call_count, 2)

    def test_final_read_timeout_does_not_repeat_publish_or_demote_latest(self):
        release = self.repo.release
        failed = False

        def read(version):
            nonlocal failed
            if not failed and "PATCH" in self.repo.writes:
                failed = True
                raise subprocess.TimeoutExpired("final read", 1)
            return release(version)

        with patch.object(self.repo, "release", read):
            self.publish()
        self.assertTrue(failed)
        self.assertEqual(self.repo.writes.count("PATCH"), 1)
        self.assertEqual(self.repo.latest, VERSION)
        self.assertFalse(self.repo.row["draft"])

    def test_latest_can_lag_without_resubmitting_publication(self):
        with patch.object(self.repo, "latest_version", side_effect=["v1.2.2", "v1.2.2", None, VERSION]):
            self.publish()
        self.assertEqual(self.repo.writes.count("PATCH"), 1)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertFalse(self.repo.row["draft"])

    def test_publication_not_confirmed_if_latest_did_not_advance(self):
        with patch.object(self.repo, "latest_version", return_value="v1.2.2"), \
                self.assertRaisesRegex(ValueError, "已发布，最新正式版标记核验待完成"):
            self.publish()
        self.assertEqual(self.repo.writes.count("PATCH"), 1)
        self.assertEqual(self.sleep.call_count, 2)
        self.assertFalse(self.repo.row["draft"])

    def test_failed_publish_keeps_draft_without_automatic_second_patch(self):
        api = self.repo.api

        def fail_patch(path, method, body):
            if method == "PATCH":
                raise subprocess.TimeoutExpired("publish", 1)
            return api(path, method, body)

        with patch.object(self.repo, "api", side_effect=fail_patch) as request, \
                self.assertRaisesRegex(ValueError, "发布后回读失败"):
            self.publish()
        self.assertEqual([c.args[1] for c in request.call_args_list], ["POST", "PATCH"])
        self.assertTrue(self.repo.row["draft"])

    def test_preserve_foreign_draft_conflicting_assets_and_published_release(self):
        for case in ("author", "body", "prerelease", "asset", "tag", "published_incomplete"):
            with self.subTest(case=case):
                self.repo = LocalRepository()
                self.repo.seed(SPEC, {"SHA256SUMS": b"different"} if case == "asset" else {},
                               draft=case != "published_incomplete")
                if case == "author":
                    self.repo.row["author"]["login"] = "other"
                if case in ("body", "prerelease"):
                    self.repo.row[case] = True if case == "prerelease" else "不同说明"
                if case == "tag":
                    self.repo.oid = "e" * 40
                original = deepcopy(self.repo.row)
                with self.assertRaises(ValueError):
                    self.publish()
                self.assertEqual(self.repo.row, original)
                self.assertFalse(self.repo.writes)
        self.sleep.assert_not_called()

    def test_download_requires_expected_names_complete_state_size_and_hash(self):
        self.repo.seed(SPEC, self.files)
        self.assertEqual(delivery.read_assets(self.repo, self.repo.row), self.files)
        for key, value in (("name", "extra.exe"), ("state", "starter"), ("size", 0),
                           ("digest", "sha256:" + "0" * 64), ("duplicate", None)):
            with self.subTest(key=key):
                row = deepcopy(self.repo.row)
                if key == "duplicate":
                    row["assets"].append(row["assets"][0])
                else:
                    row["assets"][0][key] = value
                with self.assertRaises(ValueError):
                    delivery.read_assets(self.repo, row)

    def test_invalid_sha256sums_stops_before_draft_creation(self):
        self.files["SHA256SUMS"] = b"wrong"
        with self.assertRaises(ValueError):
            self.publish()
        self.assertFalse(self.repo.writes)

    def test_correct_sha256_does_not_excuse_invalid_package_structure(self):
        # 每个变体都重新计算 ZIP 外部摘要，确保拒绝原因是内部结构或权限。
        for variant in (
            dict(root_version="v1.2.4"),
            dict(include_manifest=False),
            dict(mode=None),
            dict(mode=0o755),
            dict(path="skills/demo/README.md"),
        ):
            with self.subTest(**variant):
                self.repo = LocalRepository()
                self.files = artifacts(self.commit, **variant)
                with self.assertRaises(ValueError):
                    self.publish()
                self.assertFalse(self.repo.writes)

    def test_legacy_formats_are_only_accepted_for_their_historical_versions(self):
        for version, options in (
            ("v0.4.0", dict(include_manifest=False)),
            ("v0.5.1", dict(mode=None)),
        ):
            with self.subTest(version=version):
                files = artifacts(self.commit, version, **options)
                delivery.verify_files(version, self.commit, files)
                with self.assertRaises(ValueError):
                    delivery.verify_files(version, self.commit, files, new_build=True)
        for version, options in (
            ("v0.5.1", dict(include_manifest=False)),
            ("v0.4.0", dict(root_version="v0.3.1", include_manifest=False)),
        ):
            with self.subTest(version=version, **options), self.assertRaises(ValueError):
                delivery.verify_files(version, self.commit, artifacts(self.commit, version, **options))

    def test_publishing_an_older_version_cannot_move_latest_backwards(self):
        # v1.2.10 按语义版本高于 v1.2.3，不能使用字符串比较。
        self.repo.latest = "v1.2.10"
        self.publish()
        self.assertFalse(self.repo.row["draft"])
        self.assertEqual(self.repo.latest, "v1.2.10")

    def test_newer_version_can_become_latest(self):
        self.repo.latest = "v1.2.2"
        self.publish()
        self.assertFalse(self.repo.row["draft"])
        self.assertEqual(self.repo.latest, VERSION)

    @staticmethod
    def gh_error(status):
        # gh api --include 把 HTTP 状态与响应写到 stdout，非 2xx 时退出码为 1。
        output = (f"HTTP/2.0 {status}\r\nContent-Type: application/json\r\n\r\n"
                  '{"message":"fixture-private-404"}').encode()
        return subprocess.CalledProcessError(1, ["gh", "api"], output=output,
                                             stderr=b"gh: fixture-private-404")

    def check_latest_with_gh(self, responses):
        self.enterContext(patch.object(LocalRepository, "latest_version", delivery.Repository.latest_version))
        return self.enterContext(patch.object(delivery, "run", side_effect=responses))

    def test_first_release_accepts_confirmed_latest_404(self):
        published = b'HTTP/2.0 200 OK\r\n\r\n' + json.dumps(dict(
            tag_name=VERSION, draft=False, prerelease=False, published_at="2026-01-01",
        )).encode()
        gh = self.check_latest_with_gh([self.gh_error("404 Not Found"), published])
        self.publish()
        self.assertEqual(gh.call_args_list, [call("gh", "api", "repos/local/releases/latest",
                                                  "--include", token=self.repo.read_token)] * 2)
        self.assertFalse(self.repo.row["draft"])
        self.assertEqual(self.repo.latest, VERSION)
        self.sleep.assert_not_called()

    def test_latest_permission_or_transport_failure_keeps_draft(self):
        for failure, attempts in (
            (self.gh_error("403 Forbidden"), 1),
            (self.gh_error("502 Bad Gateway"), 3),
            (subprocess.TimeoutExpired(["gh", "api"], 90), 3),
            (subprocess.CalledProcessError(1, ["gh", "api"], output=b'{"status":404}',
                                           stderr=b"fixture-private-404"), 3),
        ):
            with self.subTest(failure=failure), patch.object(
                LocalRepository, "latest_version", delivery.Repository.latest_version
            ), patch.object(delivery, "run", side_effect=failure) as gh:
                self.repo = LocalRepository()
                self.repo.latest = "v1.2.10"
                with self.assertRaises(ValueError) as raised:
                    self.publish()
                self.assertNotIn("fixture-private", str(raised.exception))
                self.assertEqual(gh.call_count, attempts)
                self.assertTrue(self.repo.row["draft"])
                self.assertEqual(self.repo.latest, "v1.2.10")
                self.assertNotIn("PATCH", self.repo.writes)

    def test_recovered_latest_query_respects_higher_existing_version(self):
        response = b'HTTP/1.1 200 OK\nContent-Type: application/json\n\n' + json.dumps(dict(
            tag_name="v1.2.10", draft=False, prerelease=False, published_at="2026-01-01",
        )).encode()
        self.repo.latest = "v1.2.10"
        gh = self.check_latest_with_gh([self.gh_error("503 Service Unavailable"), response])
        self.publish()
        self.assertEqual(gh.call_count, 2)
        self.assertFalse(self.repo.row["draft"])
        self.assertEqual(self.repo.latest, "v1.2.10")

    def test_malformed_latest_success_never_promotes_or_publishes(self):
        self.enterContext(patch.object(LocalRepository, "latest_version", delivery.Repository.latest_version))
        for body in (b"not-json", b"[]", b"{}", b'{"tag_name":null}',
                     b'{"tag_name":"v1.2.3-beta.1","draft":false,"prerelease":true,"published_at":"2026-01-01"}'):
            with self.subTest(body=body), patch.object(delivery, "run", return_value=b"HTTP/2.0 200 OK\n\n" + body):
                self.repo = LocalRepository()
                with self.assertRaises(ValueError):
                    self.publish()
                self.assertTrue(self.repo.row["draft"])
                self.assertNotIn("PATCH", self.repo.writes)

    def test_changed_draft_after_upload_is_not_published(self):
        upload = self.repo.upload

        def changed(version, file):
            upload(version, file)
            self.repo.row["body"] = "外部修改"

        with patch.object(self.repo, "upload", changed), self.assertRaises(ValueError):
            self.publish()
        self.assertTrue(self.repo.row["draft"])
        self.assertNotIn("PATCH", self.repo.writes)
        self.assertEqual(self.repo.writes, ["POST", "SHA256SUMS"])


class LocalSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        (root / "empty-template").mkdir()
        env = isolated_git_env(root, os.environ)
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(chdir(root))
        self.enterContext(patch.object(delivery, "sleep"))
        self.source = LocalRepository(str(root / "source.git"))
        self.target = LocalRepository(str(root / "target.git"))
        # Git 限定 file 协议，同时禁止运行任何 gh 子命令。
        run = delivery.run

        def local_git(*args, **kwargs):
            self.assertEqual(args[0], "git")
            return run(*args, **kwargs)

        self.enterContext(patch.object(delivery, "run", local_git))
        delivery.git("init", "-q", "-b", "main")
        delivery.git("config", "user.name", "Delivery Test")
        delivery.git("config", "user.email", "delivery@example.invalid")
        delivery.git("config", "push.followTags", "true")
        self.base = self.commit("基线")
        for repo in (self.source, self.target):
            delivery.git("init", "--bare", "-q", "-b", "main", repo.url)
            self.push(repo, self.base, delivery.MAIN)
        self.head = self.commit("组织提交")
        self.push(self.source, self.head, delivery.MAIN)
        delivery.git("tag", "-a", VERSION, self.head, "-m", "组织原始附注")
        self.oid = delivery.git("rev-parse", TAG)
        self.push(self.source, self.oid, TAG)

    @staticmethod
    def commit(message):
        delivery.git("commit", "--allow-empty", "-q", "-m", message)
        return delivery.git("rev-parse", "HEAD")

    @staticmethod
    def push(repo, oid, ref):
        delivery.git("push", "--quiet", "--no-follow-tags", repo.url, f"{oid}:{ref}")

    def test_fast_forward_does_not_follow_tags_and_same_tag_is_idempotent(self):
        self.assertEqual(delivery.sync_main(self.source, self.target), self.head)
        self.assertIsNone(self.target.ref(TAG))
        delivery.ensure_tag(self.target, TAG, self.oid)
        with patch.object(self.target, "push", side_effect=AssertionError):
            self.assertEqual(delivery.sync_main(self.source, self.target), self.head)
            delivery.ensure_tag(self.target, TAG, self.oid)
        self.assertEqual(self.target.ref(TAG), self.oid)

    def test_refuse_divergent_main_and_preserve_independent_commit(self):
        delivery.git("switch", "-q", "-c", "private", self.base)
        independent = self.commit("个人独有提交")
        self.push(self.target, independent, delivery.MAIN)
        with self.assertRaisesRegex(ValueError, "领先或分叉"):
            delivery.sync_main(self.source, self.target)
        self.assertEqual(self.target.ref(delivery.MAIN), independent)
        self.assertEqual(self.source.ref(delivery.MAIN), self.head)

    def test_advance_again_when_source_changes_during_push(self):
        newer = self.commit("同步期间合入的新提交")
        push = self.target.push

        def advance(oid, ref):
            push(oid, ref)
            if oid == self.head:
                self.push(self.source, newer, delivery.MAIN)

        with patch.object(self.target, "push", advance):
            self.assertEqual(delivery.sync_main(self.source, self.target), newer)
        self.assertEqual(self.target.ref(delivery.MAIN), newer)

    def test_main_push_timeout_after_success_does_not_repeat_write(self):
        push = self.target.push

        def lose_response(oid, ref):
            push(oid, ref)
            raise subprocess.TimeoutExpired("git push", 1)

        with patch.object(self.target, "push", side_effect=lose_response) as attempts:
            self.assertEqual(delivery.sync_main(self.source, self.target), self.head)
        attempts.assert_called_once_with(self.head, delivery.MAIN)
        self.assertEqual(self.target.ref(delivery.MAIN), self.head)

    def test_main_push_timeout_before_write_retries_if_both_refs_unchanged(self):
        push = self.target.push

        def fail_once(oid, ref):
            if attempts.call_count == 1:
                raise subprocess.TimeoutExpired("git push", 1)
            push(oid, ref)

        with patch.object(self.target, "push", side_effect=fail_once) as attempts:
            self.assertEqual(delivery.sync_main(self.source, self.target), self.head)
        self.assertEqual(attempts.call_args_list, [call(self.head, delivery.MAIN)] * 2)
        self.assertEqual(self.target.ref(delivery.MAIN), self.head)

    def test_main_continuous_source_updates_and_timeouts_share_three_attempts(self):
        heads = [self.head]
        push = self.target.push

        def advance_and_lose_response(oid, ref):
            self.assertEqual(oid, heads[-1])
            push(oid, ref)
            heads.append(self.commit(f"并发合入 {len(heads)}"))
            self.push(self.source, heads[-1], ref)
            raise subprocess.TimeoutExpired("git push", 1)

        with patch.object(self.target, "push", side_effect=advance_and_lose_response) as attempts:
            with self.assertRaises(ValueError):
                delivery.sync_main(self.source, self.target)
        self.assertEqual(attempts.call_count, 3)
        self.assertEqual(self.target.ref(delivery.MAIN), heads[-2])
        self.assertEqual(self.source.ref(delivery.MAIN), heads[-1])

    def test_main_push_timeout_with_divergent_target_stops_without_retry(self):
        delivery.git("switch", "-q", "-c", "private", self.base)
        independent = self.commit("超时期间个人仓库独有提交")

        def diverge(oid, ref):
            self.push(self.target, independent, ref)
            raise subprocess.TimeoutExpired("git push", 1)

        with patch.object(self.target, "push", side_effect=diverge) as attempts:
            with self.assertRaises(ValueError):
                delivery.sync_main(self.source, self.target)
        attempts.assert_called_once_with(self.head, delivery.MAIN)
        self.assertEqual(self.target.ref(delivery.MAIN), independent)
        self.assertEqual(self.source.ref(delivery.MAIN), self.head)

    def test_release_ref_is_read_back_and_peeled_before_publishing(self):
        # 首次推送轻量标签，或对预检确认的既有附注标签发布草稿，均须保留原对象。
        self.push(self.target, self.head, delivery.MAIN)
        for repo, existing in ((self.target, None), (self.source, self.oid)):
            with self.subTest(existing=existing):
                oid = delivery.confirmed_release_tag(repo, VERSION, self.head, existing)
                self.assertEqual(oid, existing or self.head)
                self.assertEqual(repo.ref(TAG), oid)
                delivery.publish(repo, SPEC, artifacts(self.head), self.head, oid, True, AUTHOR)
                self.assertFalse(repo.row["draft"])
                self.assertEqual(repo.ref(TAG), oid)
        with self.assertRaisesRegex(ValueError, "未指向锁定提交"):
            delivery.confirmed_release_tag(self.source, VERSION, self.base, self.oid)
        with self.assertRaisesRegex(ValueError, "对象发生变化"):
            delivery.confirmed_release_tag(self.target, VERSION, self.head, self.oid)

    def test_tag_conflict_even_when_the_peeled_commit_matches(self):
        self.push(self.target, self.head, TAG)
        self.assertNotEqual(self.head, self.oid)
        with self.assertRaisesRegex(ValueError, "对象冲突"):
            delivery.ensure_tag(self.target, TAG, self.oid)
        self.assertEqual(self.target.ref(TAG), self.head)

    def test_mirror_older_release_uses_original_tag_and_bytes_without_promoting_it(self):
        newer = self.commit("后续主分支变更")
        self.push(self.source, newer, delivery.MAIN)
        self.source.latest = self.target.latest = "v1.2.4"
        files = artifacts(self.head)
        self.source.seed(SPEC, files)
        self.assertEqual(self.target.ref(delivery.MAIN), self.base)
        self.assertFalse(delivery.ancestor(self.head, self.base))
        self.assertIsNone(self.target.ref(TAG))
        delivery.sync_release(self.source, self.target, VERSION, self.head, AUTHOR)
        self.assertEqual(self.target.ref(delivery.MAIN), newer)
        self.assertEqual(self.target.ref(TAG), self.oid)
        self.assertEqual(self.target.files, files)
        self.assertEqual(delivery.metadata(self.target.row), SPEC)
        self.assertFalse(self.target.row["draft"])
        self.assertEqual(self.target.latest, "v1.2.4")
        self.target.writes.clear()
        delivery.sync_release(self.source, self.target, VERSION, self.head, AUTHOR)
        self.assertFalse(self.target.writes)

    def test_target_main_is_rechecked_after_downloading_before_creating_tag(self):
        self.source.seed(SPEC, artifacts(self.head))
        # 第一次读取时个人 main 落后，快进成功。模拟下载期间目标端退回了旧提交。
        with patch.object(self.target, "fetch", side_effect=[self.base, self.base]) as fetch, \
                self.assertRaisesRegex(ValueError, "个人 main 尚未包含"):
            delivery.sync_release(self.source, self.target, VERSION, self.head, AUTHOR)
        self.assertEqual(fetch.call_args_list, [call(delivery.MAIN), call(delivery.MAIN)])
        self.assertIsNone(self.target.ref(TAG))
        self.assertFalse(self.target.writes)

    def test_beta_mirror_preserves_prerelease_without_promoting_it(self):
        beta = "v1.3.0-beta.1"
        ref = delivery.tag_ref(beta)
        self.push(self.source, self.head, ref)
        self.target.latest = VERSION
        spec = dict(SPEC, tag_name=beta, prerelease=True)
        self.source.seed(spec, artifacts(self.head, beta))
        with patch.object(self.source, "latest_version", side_effect=AssertionError), \
                patch.object(self.target, "latest_version", side_effect=AssertionError):
            delivery.sync_release(self.source, self.target, beta, self.head, AUTHOR)
        self.assertEqual(self.target.ref(ref), self.head)
        self.assertEqual(delivery.metadata(self.target.row), spec)
        self.assertEqual(self.target.latest, VERSION)

    def test_wrong_commit_unpublished_or_corrupt_source_never_creates_target_tag(self):
        self.source.seed(SPEC, artifacts(self.head), draft=True)
        with self.assertRaisesRegex(ValueError, "尚未发布"):
            delivery.sync_release(self.source, self.target, VERSION, self.head, AUTHOR)
        self.source.row.update(draft=False, published_at="2026-01-01")
        with self.assertRaisesRegex(ValueError, "发布提交"):
            delivery.sync_release(self.source, self.target, VERSION, self.base, AUTHOR)
        self.source.files["SHA256SUMS"] = b"corrupt"
        with self.assertRaisesRegex(ValueError, "摘要不符"):
            delivery.sync_release(self.source, self.target, VERSION, self.head, AUTHOR)
        self.assertIsNone(self.target.ref(TAG))
        self.assertFalse(self.target.writes)


if __name__ == "__main__":
    unittest.main()
