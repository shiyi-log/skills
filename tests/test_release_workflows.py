"""用离线场景核实发布入口、任务权限和正式构建的提交绑定。"""

import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT), *sys.path]):
    from tools import delivery as d


def workflow(name):
    return yaml.load((ROOT / f".github/workflows/{name}.yml").read_text(), Loader=yaml.BaseLoader)


class WorkflowTests(unittest.TestCase):
    def test_release_uses_the_same_input_commit_for_plan_build_publish_and_mirror(self):
        jobs = workflow("release")["jobs"]
        steps = jobs["prepare"]["steps"]
        plan = next(s for s in jobs["checks"]["steps"] if s.get("id") == "plan")
        build = next(s for s in steps if "package_release.py" in s.get("run", ""))
        publish = next(s for s in jobs["publish"]["steps"] if "delivery.py publish" in s.get("run", ""))
        for step in (plan, build, publish):
            self.assertEqual(step["env"]["COMMIT"], "${{ inputs.commit }}")
        self.assertEqual(jobs["mirror"]["with"], {
            "commit": "${{ inputs.commit }}", "version": "${{ inputs.version }}",
        })
        commands = build["run"].splitlines()
        self.assertEqual(commands[:3], [
            'test "$COMMIT" = "$GITHUB_SHA"',
            'test "$(git rev-parse HEAD)" = "$COMMIT"',
            'python -I tools/package_release.py "$COMMIT" "$RUNNER_TEMP/release"',
        ])

    def test_pr_and_release_run_same_checks_without_repository_write_access(self):
        pr = workflow("pr-ci")
        release = workflow("release")
        self.assertEqual(set(pr["on"]), {"pull_request", "merge_group"})
        self.assertEqual(pr["jobs"]["checks"]["name"], "Project PR CI")
        self.assertEqual(pr["permissions"], {"contents": "read"})
        self.assertNotIn("secrets.", json.dumps(pr))
        self.assertNotIn("permissions", pr["jobs"]["checks"])
        self.assertEqual(release["jobs"]["prepare"]["permissions"], {"contents": "read", "id-token": "write"})
        self.assertEqual(release["jobs"]["checks"]["permissions"], {"contents": "read"})
        for job in [pr["jobs"]["checks"], release["jobs"]["checks"]]:
            self.assertIn("./.github/actions/check-project", [s.get("uses") for s in job["steps"]])
        composite = (ROOT / ".github/actions/check-project/action.yml").read_text()
        self.assertIn("tools/check_project.py", composite)
        self.assertNotIn("secrets.", composite)

    def test_checks_must_pass_before_the_locked_build_and_upload(self):
        jobs = workflow("release")["jobs"]
        checks, prepare = jobs["checks"], jobs["prepare"]
        self.assertEqual(checks["outputs"], {"build": "${{ steps.plan.outputs.build }}"})
        check, = [s for s in checks["steps"] if s.get("uses") == "./.github/actions/check-project"]
        self.assertEqual(check["if"], "steps.plan.outputs.build == 'true'")
        self.assertNotIn("continue-on-error", json.dumps(checks))
        self.assertNotIn("S3_ARTIFACT_", json.dumps(checks))
        self.assertNotIn("check-project", json.dumps(prepare))
        self.assertEqual(prepare["needs"], "checks")
        self.assertIn("needs.checks.result == 'success' && needs.checks.outputs.build == 'true'", prepare["if"])
        self.assertNotIn("||", prepare["if"])
        self.assertEqual(prepare["steps"][0]["with"]["ref"], "${{ github.sha }}")
        self.assertEqual(jobs["publish"]["if"], "needs.prepare.result == 'success'")

    def test_existing_release_skips_both_oidc_jobs_but_still_verifies_mirror(self):
        mirror = workflow("release")["jobs"]["mirror"]
        self.assertEqual(mirror["needs"], ["checks", "prepare", "publish"])
        self.assertEqual(" ".join(mirror["if"].split()),
                         "!cancelled() && needs.checks.result == 'success' && "
                         "((needs.checks.outputs.build == 'true' && needs.prepare.result == 'success' && "
                         "needs.publish.result == 'success') || "
                         "(needs.checks.outputs.build == 'false' && needs.prepare.result == 'skipped' && "
                         "needs.publish.result == 'skipped'))")

    def test_pr_checks_the_release_transfer_lock_without_aws(self):
        actions = ROOT / ".github/actions"
        checks = yaml.load((actions / "check-project/action.yml").read_text(), Loader=yaml.BaseLoader)
        release = yaml.load((actions / "s3-artifact/action.yml").read_text(), Loader=yaml.BaseLoader)
        probe, = [s for s in checks["runs"]["steps"] if "s3-artifact/requirements.txt" in s.get("run", "")]
        installer, = [s for s in release["runs"]["steps"] if s.get("id") == "deps"]
        self.assertEqual(probe["if"], "github.event_name == 'pull_request' || github.event_name == 'merge_group'")
        for step in (probe, installer):
            for option in ("--isolated", "--only-binary=:all:", "--require-hashes", "--target"):
                self.assertIn(option, step["run"])
            self.assertNotIn("--no-deps", step["run"])
        self.assertIn("python -I -S", probe["run"])
        self.assertIn("import boto3", probe["run"])
        self.assertNotIn("AWS_", probe["run"])

    def test_writes_only_from_main_and_mirror_is_invoked_explicitly(self):
        release, sync = workflow("release"), workflow("sync-main")
        self.assertEqual(set(release["on"]), {"workflow_dispatch"})
        self.assertEqual(set(sync["on"]), {"push", "workflow_call", "workflow_dispatch"})
        self.assertEqual(sync["on"]["push"], {"branches": ["main"]})
        for flow, job in [(release, "checks"), (release, "prepare"), (sync, "mirror")]:
            self.assertEqual(flow["permissions"], {"contents": "read"})
            guard = flow["jobs"][job]["if"]
            for value in (d.SOURCE, str(d.IDS[d.SOURCE]), d.MAIN):
                self.assertIn(value, guard)
            for spec in flow["jobs"].values():
                for step in spec.get("steps", []):
                    if step.get("uses", "").startswith("actions/"):
                        self.assertRegex(step["uses"], r"@[a-f0-9]{40}$")
                    if step.get("uses", "").startswith("actions/checkout"):
                        self.assertEqual(step["with"]["persist-credentials"], "false")
        jobs = release["jobs"]
        self.assertEqual(jobs["publish"]["permissions"], {"contents": "write", "id-token": "write"})
        self.assertEqual(jobs["publish"]["needs"], "prepare")
        self.assertIn("needs.prepare.outputs.artifact", json.dumps(jobs["publish"]))
        self.assertEqual(jobs["mirror"]["needs"], ["checks", "prepare", "publish"])
        self.assertEqual(jobs["mirror"]["uses"], "./.github/workflows/sync-main.yml")
        self.assertNotIn("package_release.py", json.dumps(sync))
        self.assertEqual(json.dumps(release).count("package_release.py"), 1)
        self.assertEqual(release["concurrency"], {"group": "skills-release", "queue": "max"})
        self.assertNotIn("concurrency", jobs["publish"])
        self.assertNotEqual(sync["jobs"]["mirror"]["concurrency"]["group"], release["concurrency"]["group"])
        self.assertEqual(sync["jobs"]["mirror"]["concurrency"]["queue"], "max")

    def test_publish_downloads_only_the_prepared_s3_object(self):
        jobs = workflow("release")["jobs"]
        prepare = jobs["prepare"]
        upload = next(step for step in prepare["steps"] if step.get("id") == "archive")
        self.assertEqual(upload["uses"], "./.github/actions/s3-artifact")
        self.assertEqual(upload["with"]["operation"], "upload")
        self.assertEqual(upload["with"]["retention-days"], "30")
        self.assertEqual(prepare["outputs"]["artifact"], "${{ steps.archive.outputs.artifact-id }}")
        self.assertEqual(prepare["outputs"]["artifact_sha256"], "${{ steps.archive.outputs.artifact-sha256 }}")
        download, = [step for step in jobs["publish"]["steps"] if step.get("uses") == upload["uses"]]
        self.assertEqual(download["with"]["operation"], "download")
        self.assertEqual(download["with"]["artifact-ids"], "${{ needs.prepare.outputs.artifact }}")
        self.assertEqual(download["with"]["expected-sha256"], "${{ needs.prepare.outputs.artifact_sha256 }}")
        action = yaml.load((ROOT / ".github/actions/s3-artifact/action.yml").read_text(), Loader=yaml.BaseLoader)
        self.assertEqual(action["outputs"]["artifact-sha256"]["value"], "${{ steps.transfer.outputs.artifact-sha256 }}")
        transfer, = [step for step in action["runs"]["steps"] if step.get("id") == "transfer"]
        self.assertEqual(transfer["env"]["ARTIFACT_SHA256"], "${{ inputs.expected-sha256 }}")
        self.assertEqual(download["with"]["path"], upload["with"]["path"])

    def test_release_transfers_only_on_manual_main_dispatch(self):
        release = workflow("release")
        self.assertEqual(set(release["on"]), {"workflow_dispatch"})
        manual = "github.event_name == 'workflow_dispatch'"
        self.assertIn(manual, release["jobs"]["prepare"]["if"])
        for job in ("prepare", "publish"):
            step, = [s for s in release["jobs"][job]["steps"] if s.get("uses") == "./.github/actions/s3-artifact"]
            guard = step["if"]
            self.assertIn(manual, guard)
            self.assertNotIn("'push'", guard)
            self.assertNotIn("||", guard)
            self.assertIn("github.ref == 'refs/heads/main'", guard)

    def test_transfer_pins_destination_before_assuming_role(self):
        action = yaml.load((ROOT / ".github/actions/s3-artifact/action.yml").read_text(), Loader=yaml.BaseLoader)
        steps = action["runs"]["steps"]
        guard = steps[0]
        self.assertIn("transfer.py\" --check-context", guard["run"])
        self.assertIn("ACTIONS_ID_TOKEN_REQUEST_URL", guard["run"])
        self.assertIn("ACTIONS_ID_TOKEN_REQUEST_TOKEN", guard["run"])
        oidc, = [s for s in steps if s.get("id") == "oidc"]
        transfer, = [s for s in steps if s.get("id") == "transfer"]
        self.assertLess(steps.index(oidc), steps.index(transfer))
        self.assertEqual(oidc["with"]["output-credentials"], "true")
        self.assertEqual(oidc["with"]["output-env-credentials"], "false")
        self.assertEqual(oidc["with"]["role-to-assume"], "${{ inputs.role-arn }}")
        self.assertEqual(oidc["with"]["aws-region"], "${{ inputs.region }}")
        for step in (guard, transfer):
            self.assertEqual(step["env"]["ARTIFACT_BUCKET"], "${{ inputs.bucket }}")
            self.assertEqual(step["env"]["ARTIFACT_REGION"], "${{ inputs.region }}")
        for key in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
            output = key.lower().replace("_", "-")
            self.assertEqual(transfer["env"][key], "${{ steps.oidc.outputs." + output + " }}")
        jobs = workflow("release")["jobs"]
        for job in ("prepare", "publish"):
            step, = [s for s in jobs[job]["steps"] if s.get("uses") == "./.github/actions/s3-artifact"]
            self.assertEqual(step["with"]["bucket"], "${{ vars.S3_ARTIFACT_BUCKET }}")
            self.assertEqual(step["with"]["region"], "${{ vars.S3_ARTIFACT_REGION }}")
            self.assertEqual(step["with"]["role-arn"], "${{ vars.S3_ARTIFACT_ROLE_ARN }}")

    def test_mirror_checks_both_manual_and_release_inputs_with_a_bounded_wait(self):
        sync = workflow("sync-main")
        manual = sync["on"]["workflow_dispatch"]["inputs"]
        self.assertEqual(set(manual), {"version"})
        self.assertEqual(manual["version"]["required"], "false")
        called = sync["on"]["workflow_call"]["inputs"]
        self.assertEqual(set(called), {"version", "commit"})
        for item in called.values():
            self.assertEqual(item["required"], "true")

        job = sync["jobs"]["mirror"]
        commands = [step for step in job["steps"] if "run" in step and step.get("if") != "failure()"]
        self.assertEqual(len(commands), 1)
        self.assertEqual(shlex.split(commands[0]["run"]), ["python3", "-I", "-B", "tools/delivery.py", "sync"])
        env = commands[0]["env"]
        self.assertEqual(env["GH_TOKEN"], "${{ github.token }}")
        self.assertEqual(env["COMMIT"], "${{ inputs.commit }}")
        self.assertEqual(env["VERSION"], "${{ inputs.version }}")
        self.assertEqual(int(env["MIRROR_WAIT_SECONDS"]), 1200)
        self.assertEqual(int(job["timeout-minutes"]), 25)
        self.assertGreater(int(job["timeout-minutes"]) * 60, int(env["MIRROR_WAIT_SECONDS"]))

    def test_wrong_owner_id_or_branch_fails_before_access(self):
        env = dict(GITHUB_REPOSITORY=d.SOURCE, GITHUB_REPOSITORY_ID=str(d.IDS[d.SOURCE]), GITHUB_REF=d.MAIN)
        for change in [dict(GITHUB_REPOSITORY=d.TARGET), dict(GITHUB_REPOSITORY_ID="42"),
                       dict(GITHUB_REF="refs/heads/feature")]:
            with patch.dict(os.environ, env | change), patch.object(d, "Repository") as repo:
                with self.assertRaises(ValueError):
                    d.context()
                repo.assert_not_called()

    def test_repository_id_visibility_and_parent_must_match(self):
        valid = dict(id=d.IDS[d.SOURCE], full_name=d.SOURCE, visibility="public",
                     default_branch="main", archived=False, parent={"id": d.IDS[d.TARGET]})
        for change in [dict(id=99), dict(visibility="private"), dict(archived=True),
                       dict(default_branch="other"), dict(parent={"id": 42})]:
            with patch.object(d.Repository, "api", return_value=valid | change), self.assertRaises(ValueError):
                d.Repository(d.SOURCE, "test")


class ReleaseTests(unittest.TestCase):
    version = "v1.0.0-beta.1"
    commit = "a" * 40

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.output = self.path / "output"
        self.enterContext(patch.dict(os.environ, dict(
            VERSION=self.version, COMMIT=self.commit, GITHUB_SHA=self.commit, GITHUB_OUTPUT=str(self.output),
            GITHUB_EVENT_NAME="workflow_dispatch", TITLE="测试版本", NOTES="第一行\n第二行",
        )))
        self.repo = Mock()
        self.repo.fetch.return_value = self.commit
        self.repo.ref.return_value = None
        self.repo.release.return_value = None
        self.enterContext(patch.object(d, "context", return_value=self.repo))
        self.enterContext(patch.object(d, "ancestor", return_value=True))
        self.enterContext(patch.object(d, "git", side_effect=lambda cmd, *args:
            self.commit if cmd == "rev-parse" else f"`{self.version}` 收录了 1 个技能。"))
        self.enterContext(patch.object(sys, "argv", ["delivery", "plan"]))

    def test_version_is_validated_before_using_it_as_a_ref(self):
        for tag in ("v01.2.3", "v1.2", "1.2.3", "v1.2.3-beta.0", "v1.2.3\n", "a/b"):
            with self.assertRaises(ValueError):
                d.tag_ref(tag)
        self.assertEqual(d.tag_ref(self.version), "refs/tags/" + self.version)

    def test_wrong_sha_version_or_existing_tag_cannot_start_a_build(self):
        for change in [dict(COMMIT="b" * 40), dict(COMMIT="deadbee"), dict(VERSION="v1.0.0"),
                       dict(GITHUB_EVENT_NAME="push"), dict(NOTES=" ")]:
            with patch.dict(os.environ, change), self.assertRaises(ValueError):
                d.main()
        self.repo.ref.return_value = self.commit
        with patch.object(d, "tag_commit", return_value=self.commit), self.assertRaises(ValueError):
            d.main()
        self.assertFalse(self.output.exists())
        self.repo.push.assert_not_called()

    def test_first_plan_builds_once_existing_release_only_verifies(self):
        d.main()
        self.assertEqual(self.output.read_text(), "build=true\n")
        self.repo.ref.return_value = self.commit
        self.repo.release.return_value = dict(tag_name=self.version, name="测试版本", body="第一行\n第二行",
                                              prerelease=True, draft=False, published_at="date")
        with patch.object(d, "tag_commit", return_value=self.commit), patch.object(d, "read_assets"), \
                patch.object(d, "verify_files") as verify:
            d.main()
            verify.assert_called_once()
            self.repo.release.return_value["draft"] = True
            with self.assertRaises(ValueError):
                d.main()
        self.assertEqual(self.output.read_text(), "build=true\nbuild=false\n")
        self.repo.push.assert_not_called()

    def test_checksums_alone_do_not_establish_a_correct_version(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.comment = self.commit.encode()
            z.writestr(f"skills-{self.version}/RELEASE.json",
                       json.dumps(dict(version="v2.0.0", commit=self.commit)))
        name = f"skills-{self.version}.zip"
        checksum = hashlib.sha256(data.getvalue()).hexdigest()
        files = {name: data.getvalue(), "SHA256SUMS": f"{checksum}  {name}\n".encode()}
        with self.assertRaisesRegex(ValueError, "发行清单"):
            d.verify_files(self.version, self.commit, files)
        with self.assertRaisesRegex(ValueError, "ZIP"):
            d.verify_files(self.version, "b" * 40, files)
        with self.assertRaisesRegex(ValueError, "校验失败"):
            d.verify_files(self.version, self.commit, files | {"SHA256SUMS": b"wrong"})
