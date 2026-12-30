"""离线核对临时传输验收与正式发布的边界。"""

import json
from pathlib import Path
import unittest

import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/release.yml"
TRANSFER = "./.github/actions/s3-artifact"


class TransferProbeWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.release = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        self.jobs = self.release["jobs"]

    def test_probe_cannot_build_publish_or_mirror_a_release(self):
        self.assertEqual(set(self.release["on"]), {"workflow_dispatch"})
        mode = self.release["on"]["workflow_dispatch"]["inputs"]["transfer_check"]
        self.assertEqual(mode["type"], "choice")
        self.assertEqual(mode["default"], "off")
        self.assertEqual(mode["options"], ["off", "small", "multipart"])
        self.assertEqual(set(self.jobs), {"prepare", "publish", "mirror",
                                         "probe_checks", "probe_upload", "probe_download"})
        for name in ("prepare", "publish"):
            guard = self.jobs[name]["if"]
            self.assertIn("inputs.transfer_check == 'off'", guard)
            self.assertNotIn("||", guard)
        self.assertIn("inputs.version != 'transfer-check'", self.jobs["prepare"]["if"])
        self.assertEqual(self.jobs["publish"]["needs"], "prepare")
        self.assertEqual(self.jobs["mirror"]["needs"], ["prepare", "publish"])
        self.assertIn("inputs.transfer_check == 'off' &&", self.jobs["mirror"]["if"])
        self.assertIn("needs.prepare.result == 'success' &&", self.jobs["mirror"]["if"])

    def test_probe_checks_only_the_requested_organization_main_commit(self):
        checks = self.jobs["probe_checks"]
        self.assertEqual(checks.get("permissions", self.release["permissions"]), {"contents": "read"})
        guard = " ".join(checks["if"].split())
        required = {
            "github.event_name == 'workflow_dispatch'",
            "github.repository == 'shiyi-work/skills'",
            "github.repository_id == '1503371727'",
            "github.ref == 'refs/heads/main'",
            "(inputs.transfer_check != 'off' || inputs.version == 'transfer-check')",
        }
        self.assertEqual(set(guard.split(" && ")), required)
        params, checkout, test = checks["steps"]
        self.assertEqual(params["run"], 'test "$VALID" = true')
        self.assertNotIn("if", params)
        valid = " ".join(params["env"]["VALID"].split())
        self.assertTrue(valid.startswith("${{ ") and valid.endswith(" }}"))
        self.assertEqual(set(valid[4:-3].split(" && ")), {
            "github.run_attempt == '1'",
            "inputs.commit == github.sha",
            "inputs.version == 'transfer-check'",
            "inputs.title == 'transfer-check'",
            "inputs.notes == 'transfer-check'",
            "(inputs.transfer_check == 'small' || inputs.transfer_check == 'multipart')",
        })
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(test["uses"], "./.github/actions/check-project")
        self.assertNotIn("if", test)
        self.assertNotIn("S3_ARTIFACT_", json.dumps(checks))
        self.assertNotIn("continue-on-error", json.dumps(checks))

    def test_oidc_jobs_only_transfer_synthetic_data_after_successful_checks(self):
        upload = self.jobs["probe_upload"]
        download = self.jobs["probe_download"]
        self.assertIn("github.run_attempt == '1'", upload["if"])
        self.assertNotIn("github.run_attempt", download.get("if", ""))
        for job, dependency in ((upload, "probe_checks"), (download, "probe_upload")):
            self.assertEqual(job["needs"], dependency)
            self.assertIn(f"needs.{dependency}.result == 'success'", job["if"])
            self.assertIn("github.event_name == 'workflow_dispatch'", job["if"])
            self.assertIn("github.repository == 'shiyi-work/skills'", job["if"])
            self.assertIn("github.ref == 'refs/heads/main'", job["if"])
            self.assertEqual(job["permissions"], {"contents": "read", "id-token": "write"})
            for forbidden in ("continue-on-error", "github.token", "GH_TOKEN", "always()", "||"):
                self.assertNotIn(forbidden, json.dumps(job))
            checkout, step = job["steps"]
            self.assertRegex(checkout["uses"], r"^actions/checkout@[a-f0-9]{40}$")
            self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
            self.assertEqual(checkout["with"]["persist-credentials"], "false")
            self.assertEqual(step["uses"], TRANSFER)
            self.assertNotIn("if", step)
            self.assertNotIn("run", step)
            for name, variable in (("bucket", "BUCKET"), ("region", "REGION"), ("role-arn", "ROLE_ARN")):
                self.assertEqual(step["with"][name], "${{ vars.S3_ARTIFACT_" + variable + " }}")
            self.assertEqual(step["with"]["mode"], "${{ inputs.transfer_check }}")

    def test_retry_download_uses_original_key_and_digest(self):
        upload = self.jobs["probe_upload"]
        self.assertEqual(upload["steps"][-1]["id"], "transfer")
        self.assertEqual(upload["outputs"], {
            "artifact": "${{ steps.transfer.outputs.artifact-id }}",
            "sha256": "${{ steps.transfer.outputs.artifact-sha256 }}",
        })
        download = self.jobs["probe_download"]["steps"][-1]["with"]
        self.assertEqual(download["artifact-ids"], "${{ needs.probe_upload.outputs.artifact }}")
        self.assertEqual(download["expected-sha256"], "${{ needs.probe_upload.outputs.sha256 }}")

    def test_composite_keeps_credentials_in_the_checked_step(self):
        path = WORKFLOW.parents[1] / "actions/s3-artifact/action.yml"
        action = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        steps = action["runs"]["steps"]
        preflight = steps[0]
        oidc, = [s for s in steps if s.get("id") == "oidc"]
        transfer, = [s for s in steps if s.get("id") == "transfer"]
        self.assertIn('probe.py" --check-context', preflight["run"])
        self.assertIn('probe.py"', transfer["run"])
        self.assertLess(steps.index(oidc), steps.index(transfer))
        for step in steps:
            if "uses" in step:
                self.assertRegex(step["uses"], r"@[a-f0-9]{40}$")
        for field in ("ARTIFACT_BUCKET", "ARTIFACT_REGION", "PROBE_MODE", "ARTIFACT_ID", "ARTIFACT_SHA256"):
            self.assertEqual(preflight["env"][field], transfer["env"][field])
        self.assertEqual(oidc["with"]["output-env-credentials"], "false")
        self.assertEqual(oidc["with"]["output-credentials"], "true")
        for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
            output = key.lower().replace("_", "-")
            self.assertEqual(transfer["env"][key], "${{ steps.oidc.outputs." + output + " }}")
            self.assertTrue(all(key not in s.get("env", {}) for s in steps if s is not transfer))
