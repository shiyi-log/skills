"""Offline checks. Run python -m unittest discover -s .github/actions/s3-artifact."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import transfer


BUCKET = "offline-skills-bucket"
SHA = "a" * 40
ROOT = "skills/v1/1503371727/"


class Store:
    def __init__(self):
        self.objects = {}
        self.listed = []

    def check(self, bucket, key):
        if bucket != BUCKET or not key.startswith(ROOT):
            raise AssertionError("Unexpected bucket or prefix")

    def upload_file(self, file, bucket, key, ExtraArgs):
        self.check(bucket, key)
        self.objects[key] = (Path(file).read_bytes(), ExtraArgs)

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        return self

    def paginate(self, Bucket, Prefix):
        self.check(Bucket, Prefix)
        self.listed.append(Prefix)
        for key in self.objects:
            if key.startswith(Prefix):
                yield {"Contents": [{"Key": key}]}

    def head_object(self, Bucket, Key):
        self.check(Bucket, Key)
        return self.objects[Key][1]

    def download_file(self, bucket, key, file):
        self.check(bucket, key)
        Path(file).write_bytes(self.objects[key][0])


class Transfer(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.source = self.folder / "build"
        self.source.mkdir()
        self.dest = self.folder / "output"
        self.prefix = ROOT + "123/"
        self.store = Store()
        pin = patch.object(transfer, "BUCKET_SHA256", hashlib.sha256(BUCKET.encode()).hexdigest(), create=True)
        pin.start()
        self.addCleanup(pin.stop)
        context = patch.dict(os.environ, GITHUB_OUTPUT=str(self.folder / "outputs"),
                             GITHUB_SHA=SHA, GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="1",
                             GITHUB_REPOSITORY="shiyi-work/skills", GITHUB_REPOSITORY_ID="1503371727",
                             GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="workflow_dispatch",
                             GITHUB_WORKFLOW_REF="shiyi-work/skills/.github/workflows/release.yml@refs/heads/main",
                             ARTIFACT_BUCKET=BUCKET, ARTIFACT_REGION="ap-southeast-1",
                             RUNNER_TEMP=str(self.folder), GITHUB_JOB="prepare", ARTIFACT_OP="upload",
                             ARTIFACT_DAYS="7", ARTIFACT_LEVEL="0", ARTIFACT_MISSING="error",
                             ARTIFACT_NAME="app", ARTIFACT_MERGE="false",
                             ARTIFACT_PATTERN="", ARTIFACT_ID="", ARTIFACT_SHA256="",
                             ARTIFACT_PATH=str(self.source))
        context.start()
        self.addCleanup(context.stop)

    def send(self):
        transfer.upload(self.store, self.folder)

    def receive(self):
        os.environ["ARTIFACT_PATH"] = str(self.dest)
        transfer.download(self.store, self.folder)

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

    def test_retry_rejects_existing_files_before_storage_access(self):
        (self.source / "file").write_bytes(b"prepared")
        self.send()
        key, sha = self.prepared()
        os.environ.update(GITHUB_RUN_ATTEMPT="2", ARTIFACT_NAME="", ARTIFACT_ID=key, ARTIFACT_SHA256=sha)
        self.dest.mkdir()
        self.store = Mock(spec=Store, wraps=self.store)
        for name in ("file", "extra", ".hidden"):
            with self.subTest(name=name):
                stale = self.dest / name
                stale.write_bytes(b"previous")
                with self.assertRaisesRegex(ValueError, "empty directory"):
                    self.receive()
                self.assertEqual(self.store.mock_calls, [])
                self.assertEqual({p.name: p.read_bytes() for p in self.dest.iterdir()}, {name: b"previous"})
                stale.unlink()
        self.receive()
        self.assertEqual((self.dest / "file").read_bytes(), b"prepared")

    def test_download_rechecks_directory_before_extraction(self):
        (self.source / "file").write_bytes(b"prepared")
        self.send()
        download = self.store.download_file

        def add_file(*args):
            download(*args)
            self.dest.mkdir()
            (self.dest / "extra").write_bytes(b"concurrent")

        with patch.object(self.store, "download_file", side_effect=add_file):
            with self.assertRaisesRegex(ValueError, "empty directory"):
                self.receive()
        self.assertFalse((self.dest / "file").exists())
        self.assertEqual((self.dest / "extra").read_bytes(), b"concurrent")

    def test_extract_does_not_replace_files_created_after_preflight(self):
        archive = self.folder / "test.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("file", b"prepared")
        self.dest.mkdir()
        target = self.dest / "file"
        target.write_bytes(b"concurrent")
        with self.assertRaises(FileExistsError):
            transfer.extract(archive, self.dest, set())
        self.assertEqual(target.read_bytes(), b"concurrent")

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
                    "v1/1503371727/123/1/app.zip", "other/" + self.prefix + "1/app.zip",
                    "Skills/v1/1503371727/123/1/app.zip", "skills-old/v1/1503371727/123/1/app.zip",
                    "skills/v1/1495808016/123/1/app.zip", ROOT + "124/1/app.zip",
                    self.prefix + "1/../app.zip", self.prefix + "1/%2e%2e%2fapp.zip",
                    self.prefix + "1/..\\app.zip", self.prefix + "01/app.zip",
                    self.prefix + "0/app.zip", self.prefix + "1/sub/app.zip", self.prefix + "1/app"):
            with self.subTest(key=key):
                os.environ["ARTIFACT_ID"] = key
                with self.assertRaises((FileNotFoundError, ValueError)):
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
            head.assert_called_once_with(Bucket=BUCKET, Key=key)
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
            transfer.upload(self.store, work)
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
        self.assertEqual(self.store.listed, [self.prefix])

    def test_context_rejects_wrong_destination_and_untrusted_runs(self):
        bad = {
            "ARTIFACT_BUCKET": ["", BUCKET.upper(), BUCKET + "-other", BUCKET + "/skills"],
            "ARTIFACT_REGION": ["us-east-1", "AP-SOUTHEAST-1", ""],
            "GITHUB_REPOSITORY": ["shiyi-log/skills", "shiyi-work/Skills", "shiyi-work/skills-old"],
            "GITHUB_REPOSITORY_ID": ["1495808016", "1503371727/", ""],
            "GITHUB_EVENT_NAME": ["pull_request", "push", "workflow_call"],
            "GITHUB_REF": ["refs/tags/v1.0.0", "refs/heads/main2"],
            "GITHUB_WORKFLOW_REF": [os.environ["GITHUB_WORKFLOW_REF"].replace("release", "pr-ci")],
            "GITHUB_RUN_ID": ["0", "01", "1/../2", "４", " "],
            "GITHUB_RUN_ATTEMPT": ["0", "01", "+1", "../1", "1\n", "٣"],
            "GITHUB_SHA": ["", SHA + "/x", "z" * 40],
        }
        self.assertEqual(transfer.scope(), (BUCKET, self.prefix))
        for field, values in bad.items():
            for value in values:
                with self.subTest(field=field, value=value), patch.dict(os.environ, {field: value}):
                    with self.assertRaises(ValueError):
                        transfer.scope()
                    with self.assertRaises(ValueError):
                        transfer.main()

    def test_push_rejected_for_both_release_jobs_before_client(self):
        name = "skills-" + SHA
        os.environ.update(GITHUB_EVENT_NAME="push", ARTIFACT_PATH=str(self.folder / "release"),
                          ARTIFACT_DAYS="30", ARTIFACT_NAME=name)
        with patch.object(transfer, "client") as client:
            for job, op in (("prepare", "upload"), ("publish", "download")):
                os.environ.update(GITHUB_JOB=job, ARTIFACT_OP=op)
                if op == "download":
                    os.environ.update(ARTIFACT_NAME="", ARTIFACT_ID=self.prefix + "1/" + name + ".zip",
                                      ARTIFACT_SHA256="b" * 64)
                with self.subTest(job=job), self.assertRaisesRegex(ValueError, "trusted skills release"):
                    transfer.main()
            client.assert_not_called()

    def test_check_new_lists_only_this_repository_and_reports_original_run(self):
        os.environ.update(ARTIFACT_OP="check-new", ARTIFACT_NAME="skills-" + SHA)
        self.store.objects[ROOT + "891/2/skills-" + SHA + ".zip"] = None
        with patch.object(transfer, "client", return_value=self.store):
            with self.assertRaisesRegex(RuntimeError, "run 891$"):
                transfer.main()
        self.assertEqual(self.store.listed, [ROOT])

    def test_cli_reports_only_validated_original_run_for_check_new(self):
        os.environ.update(ARTIFACT_OP="check-new", ARTIFACT_NAME="skills-" + SHA)
        self.store.objects[ROOT + "891/2/skills-" + SHA + ".zip"] = None
        with patch.object(sys, "argv", ["transfer.py"]), patch.object(transfer, "client", return_value=self.store):
            with self.assertRaises(SystemExit) as found:
                transfer.cli()
            self.assertEqual(str(found.exception), "Bundle already exists, re-run the failed jobs of run 891")
            with patch.object(self.store, "paginate", side_effect=RuntimeError("private-bucket/private-key")):
                with self.assertRaises(SystemExit) as failed:
                    transfer.cli()
            self.assertEqual(str(failed.exception), "Artifact check-new failed (RuntimeError)")
        for invalid in ("0", "01", "123\n", "４", "891/other"):
            with self.assertRaises(ValueError):
                transfer.ExistingArtifact(invalid)

    def test_misrouted_page_is_rejected_before_reading_any_object(self):
        for all_runs in (True, False):
            with self.subTest(all_runs=all_runs), patch.object(self.store, "paginate", return_value=[
                {"Contents": [{"Key": "skills-old/v1/1503371727/123/1/app.zip"}]}
            ]):
                with self.assertRaisesRegex(ValueError, "prefix"):
                    list(transfer.keys(self.store, all_runs=all_runs))

    def test_release_main_keeps_exact_key_and_30_day_tag_without_listing(self):
        stage = self.folder / "release"
        payload = {"skills-v1.2.3.zip": b"package", "SHA256SUMS": b"checksums"}
        os.environ.update(ARTIFACT_PATH=str(stage), ARTIFACT_DAYS="30", ARTIFACT_NAME="skills-" + SHA)
        with patch.object(transfer, "client", return_value=self.store), \
                patch.object(transfer, "release_payload", return_value=payload) as verified:
            transfer.main()
            verified.assert_called_once_with(stage)
            key, sha = self.prepared()
            self.assertEqual(key, self.prefix + "1/skills-" + SHA + ".zip")
            self.assertEqual(self.store.objects[key][1]["Tagging"], "retention=30")
            os.environ.update(ARTIFACT_OP="download", GITHUB_JOB="publish", GITHUB_RUN_ATTEMPT="2",
                              ARTIFACT_NAME="", ARTIFACT_ID=key, ARTIFACT_SHA256=sha)
            transfer.main()
        self.assertEqual({f.name: f.read_bytes() for f in stage.iterdir()}, payload)
        self.assertEqual(self.store.listed, [])

    def test_release_rejects_wrong_job_key_or_retention_before_client(self):
        key = self.prefix + "1/skills-" + SHA + ".zip"
        os.environ.update(ARTIFACT_PATH=str(self.folder / "release"), ARTIFACT_DAYS="30",
                          ARTIFACT_NAME="skills-" + SHA)
        with patch.object(transfer, "client") as client:
            for change in (dict(ARTIFACT_DAYS="7"), dict(GITHUB_JOB="publish"), dict(ARTIFACT_OP="other"),
                           dict(ARTIFACT_NAME="../x"), dict(ARTIFACT_PATH=str(self.source))):
                with self.subTest(change=change), patch.dict(os.environ, change), self.assertRaises(ValueError):
                    transfer.main()
            os.environ.update(GITHUB_JOB="publish", ARTIFACT_OP="download", ARTIFACT_NAME="",
                              ARTIFACT_ID=key, ARTIFACT_SHA256="b" * 64)
            for change in (dict(ARTIFACT_ID=""), dict(ARTIFACT_SHA256=""), dict(ARTIFACT_SHA256="bad"),
                           dict(GITHUB_JOB="prepare"), dict(ARTIFACT_ID=key.replace(SHA, "b" * 40)),
                           dict(ARTIFACT_ID=key.removeprefix("skills/")), dict(ARTIFACT_ID="else/" + key)):
                with self.subTest(change=change), patch.dict(os.environ, change), \
                        self.assertRaises((ValueError, FileNotFoundError)):
                    transfer.main()
            client.assert_not_called()

    def test_release_does_not_accept_extra_files_or_symlinks(self):
        stage = self.folder / "release"
        stage.mkdir()
        (stage / "skills-v1.2.3.zip").write_bytes(b"fixture")
        (stage / "SHA256SUMS").write_bytes(b"test")
        os.environ.update(ARTIFACT_NAME="skills-" + SHA, ARTIFACT_PATH=str(stage), ARTIFACT_DAYS="30")
        with patch.object(transfer, "client") as client:
            for name in (".config", "output.log", "skills-v2.0.0.zip"):
                with self.subTest(name=name):
                    extra = stage / name
                    extra.write_bytes(b"extra")
                    with self.assertRaisesRegex(ValueError, "清单|one release ZIP"):
                        transfer.main()
                    extra.unlink()
            (stage / "SHA256SUMS").unlink()
            (stage / "SHA256SUMS").symlink_to(self.folder / "elsewhere")
            with self.assertRaisesRegex(ValueError, "普通文件"):
                transfer.main()
            client.assert_not_called()

    def test_no_credentials_fallback(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(ValueError, "temporary"):
            transfer.client()

    def test_cli_does_not_echo_storage_errors(self):
        with patch.object(sys, "argv", ["transfer.py"]), \
                patch.object(transfer, "main", side_effect=RuntimeError("private-bucket/private-path")), \
                self.assertRaises(SystemExit) as error:
            transfer.cli()
        self.assertEqual(str(error.exception), "Artifact upload failed (RuntimeError)")
        self.assertTrue(error.exception.__suppress_context__)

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
