"""交付附件的体积边界。所有制品和 gh 都使用本地临时文件。"""

import io
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), str(ROOT / "tests"), *sys.path]):
    from test_delivery import LocalRepository, SPEC, VERSION, artifacts
    from tools import delivery

COMMIT = "c" * 40
ZIP = f"skills-{VERSION}.zip"


class AssetLimitTests(unittest.TestCase):
    def setUp(self):
        self.files = artifacts(COMMIT)
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, data in self.files.items():
            (self.folder / name).write_bytes(data)

    def test_exact_limits_are_inclusive(self):
        with zipfile.ZipFile(io.BytesIO(self.files[ZIP])) as archive:
            expanded = sum(item.file_size for item in archive.infolist())
        with patch.multiple(delivery, MAX_ZIP_BYTES=len(self.files[ZIP]),
                            MAX_CHECKSUM_BYTES=len(self.files["SHA256SUMS"]), MAX_EXPANDED_BYTES=expanded):
            repo = LocalRepository()
            repo.seed(SPEC, self.files)
            self.assertEqual(delivery.read_assets(repo, repo.row), self.files)
            self.assertEqual(delivery.read_build(self.folder, VERSION), self.files)
            delivery.verify_files(VERSION, COMMIT, self.files)

    def test_bad_metadata_aborts_before_any_download_even_for_partial_drafts(self):
        for name, limit in ((ZIP, delivery.MAX_ZIP_BYTES), ("SHA256SUMS", delivery.MAX_CHECKSUM_BYTES)):
            for size in (0, -1, True, 3.5, None, limit + 1):
                with self.subTest(name=name, size=size):
                    repo = LocalRepository()
                    repo.seed(SPEC, self.files, draft=True)
                    repo.row["assets"].sort(key=lambda item: item["name"] == name)
                    repo.row["assets"][-1]["size"] = size
                    repo.download = Mock()
                    with self.assertRaisesRegex(ValueError, "大小"):
                        delivery.read_assets(repo, repo.row)
                    repo.download.assert_not_called()

    def test_oversized_local_and_in_memory_assets_are_rejected_before_reading(self):
        for name, limit in ((ZIP, "MAX_ZIP_BYTES"), ("SHA256SUMS", "MAX_CHECKSUM_BYTES")):
            with self.subTest(name=name), patch.object(delivery, limit, len(self.files[name]) - 1):
                with patch.object(Path, "open", side_effect=AssertionError("不应读取制品")):
                    with self.assertRaisesRegex(ValueError, "上限"):
                        delivery.read_build(self.folder, VERSION)
                for new_build in (True, False):
                    with self.assertRaisesRegex(ValueError, "上限"):
                        delivery.verify_files(VERSION, COMMIT, self.files, new_build=new_build)

    def test_expanded_total_checked_before_any_decompression(self):
        with zipfile.ZipFile(io.BytesIO(self.files[ZIP])) as archive:
            largest = max(item.file_size for item in archive.infolist())
        with (patch.object(delivery, "MAX_EXPANDED_BYTES", largest),
              patch.object(zipfile.ZipFile, "testzip", side_effect=AssertionError("不应展开")),
              patch.object(zipfile.ZipFile, "read", side_effect=AssertionError("不应读取"))):
            for new_build in (True, False):
                with self.assertRaisesRegex(ValueError, "展开总大小"):
                    delivery.verify_files(VERSION, COMMIT, self.files, new_build=new_build)

    def test_read_build_requires_exactly_two_regular_files(self):
        extra = self.folder / "extra"
        extra.touch()
        with self.assertRaisesRegex(ValueError, "清单"):
            delivery.read_build(self.folder, VERSION)
        extra.unlink()
        (self.folder / ZIP).unlink()
        with self.assertRaisesRegex(ValueError, "清单"):
            delivery.read_build(self.folder, VERSION)
        (self.folder / ZIP).symlink_to("SHA256SUMS")
        with self.assertRaisesRegex(ValueError, "普通文件"):
            delivery.read_build(self.folder, VERSION)

    def test_read_build_checks_for_growth_and_truncation_with_a_bounded_read(self):
        for change in (-1, 8):
            def changed_file(path, mode):
                size = len(self.files[path.name])
                stream = io.BytesIO(b"x" * (size + change))
                stream.read = Mock(wraps=stream.read)
                self.addCleanup(stream.read.assert_called_once_with, size + 1)
                return stream

            with self.subTest(change=change), patch.object(Path, "open", changed_file):
                with self.assertRaisesRegex(ValueError, "大小发生变化"):
                    delivery.read_build(self.folder, VERSION)


class DownloadTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.gh = folder / "gh"
        self.attempts = folder / "attempts"
        self.enterContext(patch.dict(os.environ, PATH=str(folder), HOME=str(folder), MIRROR_TOKEN="private"))
        self.sleep = self.enterContext(patch.object(delivery, "sleep"))
        self.repo = delivery.Repository.__new__(delivery.Repository)
        self.repo.name = "local/fixture"
        self.repo.read_token = "test-token"
        self.asset = dict(name=ZIP, id=1, size=4)

    def script(self, body):
        self.gh.write_text('''#!/bin/sh
printf x >> "$HOME/attempts"
[ "$GH_TOKEN" = test-token ] && [ -z "$MIRROR_TOKEN" ] || exit 99
[ "$*" = "api repos/local/fixture/releases/assets/1 -H Accept: application/octet-stream" ] || exit 98
''' + body)
        self.gh.chmod(0o755)

    def test_direct_download_checks_size_before_starting_gh(self):
        with patch.object(subprocess, "Popen", side_effect=AssertionError("不应启动下载")):
            with self.assertRaisesRegex(ValueError, "上限"):
                self.repo.download(dict(self.asset, size=delivery.MAX_ZIP_BYTES + 1))

    def test_success_after_partial_failed_transfer(self):
        self.script('if [ ! -f "$HOME/seen" ]; then : > "$HOME/seen"; printf ab; exit 1; fi\nprintf demo')
        self.assertEqual(self.repo.download(self.asset), b"demo")
        self.assertEqual(self.attempts.read_bytes(), b"xx")
        self.sleep.assert_called_once_with(1)

    def test_response_larger_or_smaller_than_advertised_stops_immediately(self):
        for data, error in (("12345678", "超过声明大小"), ("123", "大小不符")):
            with self.subTest(data=data):
                self.script(f"printf {data}")
                with self.assertRaisesRegex(ValueError, error):
                    self.repo.download(self.asset)
                self.sleep.assert_not_called()

    def test_download_errors_are_bounded_and_do_not_expose_stderr(self):
        self.script('echo "$GH_TOKEN" >&2; exit 1')
        with self.assertRaisesRegex(ValueError, "多次下载失败") as caught:
            self.repo.download(self.asset)
        self.assertNotIn(self.repo.read_token, str(caught.exception))
        self.assertEqual(self.attempts.read_bytes(), b"xxx")
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])

    def test_transfer_timeout_retries_are_bounded(self):
        self.script("printf demo")
        with patch.object(selectors.DefaultSelector, "select", return_value=[]) as wait:
            with self.assertRaisesRegex(ValueError, "多次下载失败"):
                self.repo.download(self.asset)
        self.assertEqual(wait.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
