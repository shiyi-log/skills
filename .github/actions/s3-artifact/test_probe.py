"""No cloud sessions, requests, or delivery commands."""
from contextlib import redirect_stdout
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import probe
import test_transfer
import transfer


class ProbeStore(test_transfer.Store):
    def __init__(self):
        super().__init__()
        self.meta = SimpleNamespace(events=self)
        self.fail_duplicate = (412, "PreconditionFailed")
        self.calls = []
        self.version = "first"
        self.abort_status = 204

    def register(self, event, handler):
        if event == "after-call.s3":
            self.observer = handler
            return
        if event == "after-call.s3.AbortMultipartUpload":
            self.abort_handler = handler
            return
        self.event = event
        self.handler = handler

    def upload_file(self, file, bucket, key, ExtraArgs):
        self.check(bucket, key)
        operation = "CompleteMultipartUpload" if Path(file).stat().st_size >= 8 * 1024**2 else "PutObject"
        if self.event != "after-call.s3." + operation:
            raise AssertionError("Wrong upload operation")
        self.calls.append((operation, key))
        if key in self.objects:
            if self.objects[key] != (Path(file).read_bytes(), ExtraArgs):
                raise AssertionError("Duplicate differs from original")
            status, code = self.fail_duplicate
            self.observer(SimpleNamespace(name=operation), SimpleNamespace(status_code=status),
                          {"Error": {"Code": code}})
            self.handler(SimpleNamespace(status_code=status), {"Error": {"Code": code}})
            if status != 200:
                if operation == "CompleteMultipartUpload" and self.abort_status:
                    self.abort_handler(SimpleNamespace(status_code=self.abort_status))
                raise RuntimeError("raw sdk response")
            return
        super().upload_file(file, bucket, key, ExtraArgs)
        self.handler(SimpleNamespace(status_code=200), {})

    def head_object(self, Bucket, Key):
        version = self.version if len(self.calls) == 2 else "first"
        return dict(super().head_object(Bucket, Key), VersionId=version,
                    Expiration='expiry-date="Fri, 29 Jan 2027 00:00:00 GMT", rule-id="hidden"')

    def get_paginator(self, operation):
        raise AssertionError("Listing is forbidden")


class ProbeTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = folder / "out"
        self.key = test_transfer.ROOT + "101/1/skills-" + test_transfer.SHA + ".zip"
        self.enterContext(patch.dict(os.environ, clear=True, GITHUB_OUTPUT=str(self.out),
            RUNNER_TEMP=str(folder), GITHUB_REPOSITORY="shiyi-work/skills", GITHUB_REPOSITORY_ID="1503371727",
            GITHUB_SHA=test_transfer.SHA, GITHUB_RUN_ATTEMPT="1", GITHUB_RUN_ID="101",
            GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_JOB="probe_upload",
            GITHUB_WORKFLOW_REF="shiyi-work/skills/.github/workflows/release.yml@refs/heads/main",
            ARTIFACT_REGION="ap-southeast-1", ARTIFACT_BUCKET=test_transfer.BUCKET, PROBE_MODE="small"))
        self.enterContext(patch.object(transfer, "BUCKET_SHA256", hashlib.sha256(test_transfer.BUCKET.encode()).hexdigest()))
        self.store = ProbeStore()
        self.client = self.enterContext(patch.object(transfer, "client", return_value=self.store))
        self.log = self.enterContext(redirect_stdout(io.StringIO()))

    def roundtrip(self, mode, operation):
        os.environ["PROBE_MODE"] = mode
        probe.main()
        self.assertEqual(self.store.calls, [(operation, self.key)] * 2)
        self.assertIn(f"S3 response: {operation} 412 PreconditionFailed", self.log.getvalue())
        archive, info = self.store.objects[self.key]
        self.assertEqual(info["Tagging"], "retention=30")
        output = dict(line.split("=", 1) for line in self.out.read_text().splitlines())
        self.assertEqual(output, {"artifact-id": self.key, "artifact-sha256": hashlib.sha256(archive).hexdigest()})
        self.assertIn("2027-01-29", self.log.getvalue())
        self.assertNotIn("hidden", self.log.getvalue())
        os.environ.update(GITHUB_JOB="probe_download", ARTIFACT_ID=self.key,
                          ARTIFACT_SHA256=output["artifact-sha256"])
        probe.main()
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        probe.main()
        self.assertEqual(len(self.store.calls), 2)
        os.environ["ARTIFACT_SHA256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "checksum"):
            probe.main()

    def test_small_roundtrip(self):
        self.roundtrip("small", "PutObject")

    def test_multipart_roundtrip(self):
        self.roundtrip("multipart", "CompleteMultipartUpload")

    def test_unconfirmed_multipart_abort_is_not_a_pass(self):
        os.environ["PROBE_MODE"] = "multipart"
        for status in (None, 403):
            self.client.return_value = store = ProbeStore()
            store.abort_status = status
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, "abort not confirmed"):
                probe.main()
            self.assertFalse(self.out.exists())

    def test_rejects_untrusted_job_wrong_attempt_and_foreign_key_before_client(self):
        download = dict(GITHUB_JOB="probe_download", ARTIFACT_ID=self.key, ARTIFACT_SHA256="1" * 64)
        for change in (dict(GITHUB_JOB="prepare"), dict(GITHUB_JOB="publish"), dict(PROBE_MODE="off"),
                       dict(GITHUB_RUN_ATTEMPT="2"), dict(ARTIFACT_ID=self.key), dict(GITHUB_EVENT_NAME="push"),
                       dict(GITHUB_REPOSITORY="shiyi-log/skills"), dict(ARTIFACT_BUCKET="different"),
                       download | dict(ARTIFACT_ID=self.key.replace("/1/", "/2/"), GITHUB_RUN_ATTEMPT="2"),
                       download | dict(ARTIFACT_ID=self.key.removeprefix("skills/")),
                       download | dict(GITHUB_RUN_ID="102"), download | dict(ARTIFACT_SHA256="")):
            with self.subTest(change=change), patch.dict(os.environ, change), self.assertRaises(ValueError):
                probe.main()
        self.client.assert_not_called()

    def test_cli_preflight_needs_no_client_and_does_not_leak_errors(self):
        with patch.object(sys, "argv", ["probe.py", "--check-context"]):
            probe.cli()
            self.client.assert_not_called()
        self.store.fail_duplicate = (403, "AccessDenied")
        with patch.object(sys, "argv", ["probe.py"]), self.assertRaises(SystemExit) as error:
            probe.cli()
        self.assertEqual(str(error.exception), "Synthetic transfer failed (RuntimeError)")
        self.assertNotIn("raw sdk", self.log.getvalue())
        self.assertFalse(self.out.exists())

    def test_first_upload_failure_reports_allowlisted_fields_only(self):
        def fail(*args, **kwargs):
            self.store.observer(SimpleNamespace(name="PutObject"), SimpleNamespace(status_code=403),
                                {"Error": {"Code": "AccessDenied", "Message": "private"}},
                                context={"request": "private"})
            raise type("UntrustedDetail", (Exception,), {})("private")

        with patch.object(self.store, "upload_file", side_effect=fail) as put, \
                patch.object(sys, "argv", ["probe.py"]), self.assertRaises(SystemExit) as error:
            probe.cli()
        put.assert_called_once()
        self.assertEqual(str(error.exception), "Synthetic transfer failed (Other)")
        self.assertEqual(self.log.getvalue(), "S3 response: PutObject 403 AccessDenied\n")
        self.assertFalse(self.out.exists())

    def test_response_does_not_echo_unknown_or_malformed_fields(self):
        for code in ("AccessDenied\n::error::private", "private", [], None):
            probe.report_response(SimpleNamespace(name="private"), SimpleNamespace(status_code=499),
                                  {"Error": {"Code": code}})
        probe.report_response(SimpleNamespace(name="GetObject"), SimpleNamespace(status_code=404), None)
        self.assertEqual(self.log.getvalue(), "S3 response: Other Other Other\n" * 4
                         + "S3 response: GetObject 404 Other\n")

    def test_no_diagnostics_for_success_or_untrusted_status(self):
        for status in (200, 204, None, "403\nprivate"):
            probe.report_response(SimpleNamespace(name="PutObject"), SimpleNamespace(status_code=status),
                                  {"Error": {"Code": "AccessDenied"}})
        self.assertEqual(self.log.getvalue(), "")

    def test_rejects_success_or_wrong_error_on_repeat(self):
        for reply in ((200, ""), (412, "Other"), (409, "ConditionalRequestConflict")):
            self.client.return_value = store = ProbeStore()
            store.fail_duplicate = reply
            with self.subTest(reply=reply), self.assertRaises(RuntimeError):
                probe.main()
            self.assertFalse(self.out.exists())

    def test_rejects_version_change(self):
        self.store.version = "new"
        with self.assertRaisesRegex(ValueError, "version change"):
            probe.main()
        self.assertFalse(self.out.exists())
