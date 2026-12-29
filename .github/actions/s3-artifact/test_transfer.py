"""Offline checks. Run python -m unittest discover -s .github/actions/s3-artifact."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import transfer


class Store:
    def __init__(self):
        self.objects = {}

    def upload_file(self, file, bucket, key, ExtraArgs):
        self.objects[key] = (Path(file).read_bytes(), ExtraArgs)

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        return self

    def paginate(self, Bucket, Prefix):
        for key in self.objects:
            if key.startswith(Prefix):
                yield {"Contents": [{"Key": key}]}

    def head_object(self, Bucket, Key):
        return self.objects[Key][1]

    def download_file(self, bucket, key, file):
        Path(file).write_bytes(self.objects[key][0])


class Transfer(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.source = self.folder / "build"
        self.source.mkdir()
        self.dest = self.folder / "output"
        self.prefix = "v1/42/123/"
        self.store = Store()
        context = patch.dict(os.environ, GITHUB_OUTPUT=str(self.folder / "outputs"),
                             GITHUB_SHA="a" * 40, GITHUB_RUN_ATTEMPT="1",
                             ARTIFACT_DAYS="7", ARTIFACT_LEVEL="0", ARTIFACT_MISSING="error",
                             ARTIFACT_NAME="app", ARTIFACT_MERGE="false",
                             ARTIFACT_PATTERN="", ARTIFACT_ID="", ARTIFACT_SHA256="",
                             ARTIFACT_PATH=str(self.source))
        context.start()
        self.addCleanup(context.stop)

    def send(self):
        transfer.upload(self.store, "bucket", self.prefix, self.folder)

    def receive(self):
        os.environ["ARTIFACT_PATH"] = str(self.dest)
        transfer.download(self.store, "bucket", self.prefix, self.folder)

    def prepared(self):
        lines = (self.folder / "outputs").read_text().splitlines()
        output = dict(line.split("=", 1) for line in lines)
        return output["artifact-id"], output["artifact-sha256"]

    def test_exact_retry_and_retention(self):
        (self.source / "file").write_bytes(b"ok")
        (self.source / ".hidden").write_bytes(b"ignore")
        self.send()
        key, sha = self.prepared()
        self.assertEqual(key, self.prefix + "1/app.zip")
        self.assertEqual(sha, hashlib.sha256(self.store.objects[key][0]).hexdigest())
        self.assertEqual(self.store.objects[key][1]["Tagging"], "retention=7")
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        (self.source / "file").write_bytes(b"newer")
        self.send()
        os.environ.update(ARTIFACT_NAME="", ARTIFACT_ID=key, ARTIFACT_SHA256=sha)
        with patch.object(self.store, "get_paginator", side_effect=AssertionError("ListBucket denied")):
            self.receive()
        self.assertEqual((self.dest / "file").read_bytes(), b"ok")
        self.assertFalse((self.dest / ".hidden").exists())

    def test_replaced_object_and_metadata_cannot_replace_prepared_digest(self):
        (self.source / "file").write_bytes(b"original")
        self.send()
        key = self.prefix + "1/app.zip"
        original, info = self.store.objects[key]
        sha = hashlib.sha256(original).hexdigest()
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        (self.source / "file").write_bytes(b"replacement")
        self.send()
        other, other_info = self.store.objects[self.prefix + "2/app.zip"]
        self.assertEqual(info["Metadata"]["revision"], other_info["Metadata"]["revision"])
        self.assertNotEqual(sha, other_info["Metadata"]["sha256"])
        os.environ.update(ARTIFACT_NAME="", ARTIFACT_ID=key, ARTIFACT_SHA256=sha)
        for metadata in (other_info, info):
            with self.subTest(metadata=metadata["Metadata"]["sha256"]):
                self.store.objects[key] = (other, metadata)
                with patch.object(transfer, "extract") as extract:
                    with self.assertRaisesRegex(ValueError, "checksum"):
                        self.receive()
                    extract.assert_not_called()
                self.assertFalse(self.dest.exists())

    def test_exact_key_and_prepared_digest_must_be_paired_before_storage_access(self):
        self.store = Mock(spec=Store, wraps=self.store)
        key = self.prefix + "1/app.zip"
        for exact, sha in ((key, ""), (key, "a" * 63), (key, "z" * 64), ("", "a" * 64)):
            with self.subTest(exact=exact, sha=sha):
                os.environ.update(ARTIFACT_ID=exact, ARTIFACT_SHA256=sha)
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    self.receive()
                self.assertEqual(self.store.mock_calls, [])

    def test_invalid_exact_keys_rejected_before_storage_access(self):
        self.store = Mock(spec=Store, wraps=self.store)
        os.environ.update(GITHUB_RUN_ATTEMPT="2", ARTIFACT_NAME="", ARTIFACT_SHA256="b" * 64)
        for key in ("v1/11/123/1/app.zip", "v1/42/124/1/app.zip", self.prefix + "3/app.zip",
                    self.prefix + "0/app.zip", self.prefix + "1/sub/app.zip", self.prefix + "1/app"):
            with self.subTest(key=key):
                os.environ["ARTIFACT_ID"] = key
                with self.assertRaises(FileNotFoundError):
                    self.receive()
                self.assertEqual(self.store.mock_calls, [])

    def test_missing_exact_key_does_not_fall_back_to_another_attempt(self):
        (self.source / "file").write_bytes(b"other attempt")
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        self.send()
        key = self.prefix + "1/app.zip"
        os.environ.update(ARTIFACT_ID=key, ARTIFACT_SHA256="b" * 64)
        with patch.object(self.store, "get_paginator", side_effect=AssertionError("ListBucket denied")), \
                patch.object(self.store, "head_object", side_effect=FileNotFoundError) as head:
            with self.assertRaises(FileNotFoundError):
                self.receive()
            head.assert_called_once_with(Bucket="bucket", Key=key)
        self.assertFalse(self.dest.exists())

    def test_upload_excludes_only_its_own_archive(self):
        work = self.source / "work"
        work.mkdir()
        (self.source / "artifact.zip").write_bytes(b"original")
        write = zipfile.ZipFile.write

        def guarded_write(archive, path, *args, **kwargs):
            # Fail before a regression can start copying the growing ZIP into itself.
            self.assertFalse(Path(path).samefile(archive.filename))
            return write(archive, path, *args, **kwargs)

        with patch.object(zipfile.ZipFile, "write", guarded_write):
            transfer.upload(self.store, "bucket", self.prefix, work)
        with zipfile.ZipFile(work / "artifact.zip") as archive:
            self.assertEqual(archive.namelist(), ["artifact.zip"])
            self.assertEqual(archive.read("artifact.zip"), b"original")

    def test_scope_and_retry(self):
        objects = ["v1/11/123/1/app.zip", "v1/42/124/1/app.zip",
                   self.prefix + "3/app.zip", self.prefix + "1/app.zip", self.prefix + "2/app.zip"]
        actual = transfer.select(objects, self.prefix, 2, "app", "", "")
        self.assertEqual(actual["app"], self.prefix + "2/app.zip")
        with self.assertRaises(FileNotFoundError):
            transfer.select(objects, self.prefix, 2, "", "", objects[0])

    def test_glob_and_merge(self):
        for arch in ("amd64", "arm64"):
            (self.source / arch).write_text(arch)
            os.environ.update(ARTIFACT_NAME="bin-" + arch, ARTIFACT_PATH=str(self.source / arch))
            self.send()
        os.environ.update(ARTIFACT_NAME="", ARTIFACT_PATTERN="bin-*", ARTIFACT_MERGE="true")
        self.receive()
        self.assertEqual(sorted(f.name for f in self.dest.iterdir()), ["amd64", "arm64"])

    def test_missing_and_mismatch(self):
        with self.assertRaises(FileNotFoundError):
            self.send()
        (self.source / "test").write_text("fixture")
        self.send()
        meta = next(iter(self.store.objects.values()))[1]["Metadata"]
        for key in ("sha256", "revision"):
            with patch.dict(meta, {key: "bad"}), self.assertRaises(ValueError):
                self.receive()
            self.assertFalse(self.dest.exists())

    def test_reject_paths(self):
        for name in ("../x", "/x", "x/../y", "x\\y", "c:bad"):
            archive = self.folder / "bad.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr(name, "fixture")
            with self.assertRaises(ValueError):
                transfer.extract(archive, self.dest, set())

    def test_glob_roots_and_metadata(self):
        for name in ("a.txt", "b.txt", "ignore.log"):
            (self.source / name).write_text("ok")
        os.environ["ARTIFACT_PATH"] = str(self.source / "*.txt")
        self.send()
        record = next(iter(self.store.objects.values()))[1]
        del record["Metadata"]
        with self.assertRaisesRegex(ValueError, "metadata"):
            self.receive()
        with zipfile.ZipFile(self.folder / "artifact.zip") as z:
            self.assertEqual(sorted(z.namelist()), ["a.txt", "b.txt"])

    def test_regular_files_only(self):
        for name in ("dir/", "non:portable", "dir/../file"):
            with self.assertRaises(ValueError):
                transfer.member_parts(name)
        if os.name != "nt":
            (self.source / "link").symlink_to(self.folder, target_is_directory=True)
            with self.assertRaises(ValueError):
                self.send()

    def test_both_writes_are_conditional(self):
        client = Mock()
        transfer.protect_writes(client)
        operations = set()
        for registration in client.meta.events.register.call_args_list:
            event, handler = registration.args
            params = {}
            handler(params)
            self.assertEqual(params["IfNoneMatch"], "*")
            operations.add(event.rsplit(".", 1)[-1])
        self.assertEqual(operations, {"PutObject", "CompleteMultipartUpload"})

    def test_common_directory_root(self):
        other = self.folder / "other"
        other.mkdir()
        for base in (self.source, other):
            (base / "same").write_text(base.name)
        self.assertEqual([name for _, name in transfer.files(str(self.source))], ["same"])
        paths = f"{self.source}\n{other}"
        self.assertEqual(sorted(name for _, name in transfer.files(paths)), ["build/same", "other/same"])

    def test_nonportable_input_is_rejected_before_upload(self):
        if os.name == "nt":
            self.skipTest("Windows rejects these filenames")
        for name in ("report:latest", "report\\data"):
            path = self.source / name
            path.write_bytes(b"test")
            with self.assertRaises(ValueError):
                self.send()
            self.assertFalse(self.store.objects)
            path.unlink()

    def test_retention_tags_and_corrupt_object(self):
        (self.source / "binary").write_bytes(b"ok")
        for days in (1, 3, 7, 14, 30, 90):
            os.environ.update(ARTIFACT_NAME=f"app-{days}", ARTIFACT_DAYS=str(days))
            self.send()
            key = self.prefix + f"1/app-{days}.zip"
            meta = self.store.objects[key][1]
            self.assertEqual(meta["Tagging"], f"retention={days}")
        self.store.objects[key] = (b"corrupted", meta)
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.receive()
        self.assertFalse(self.dest.exists())
