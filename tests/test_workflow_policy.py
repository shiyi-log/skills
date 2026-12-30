"""验证共享工作流规则的静态契约，不访问或写入任何远端。"""

import json
from pathlib import Path
import unittest

import yaml


REPOSITORY = Path(__file__).resolve().parents[1]
SYNC = REPOSITORY / "skills/remote-branch-sync/SKILL.md"
REPORT = SYNC.parent / "references/sync-report.md"
PR_TO_RELEASE = REPOSITORY / "skills/pr-to-release/SKILL.md"
PR_MERGE = REPOSITORY / "skills/pr-merge/SKILL.md"
IMPLEMENT = REPOSITORY / "skills/implement-and-commit/SKILL.md"
REVIEW = REPOSITORY / "skills/project-review/SKILL.md"
LEDGER = REPOSITORY / "skills/project-ledger/SKILL.md"


class WorkflowPolicyTests(unittest.TestCase):
    def read(self, path: Path) -> str:
        return path.read_text(encoding="utf-8")

    def test_only_source_publication_can_write_and_mirror_receives_no_secrets(self) -> None:
        directory = REPOSITORY / ".github/workflows"
        for name in ("pr-ci", "release", "sync-main"):
            flow = yaml.load(self.read(directory / f"{name}.yml"), Loader=yaml.BaseLoader)
            with self.subTest(workflow=name):
                self.assertNotIn("secrets", flow["on"].get("workflow_call", {}))
                self.assertNotRegex(json.dumps(flow), r"(?i)\bsecrets\s*[.\[]")
                self.assertNotIn("MIRROR_TOKEN", flow.get("env", {}))
                for key, job in flow["jobs"].items():
                    self.assertNotIn("secrets", job)
                    self.assertNotIn("MIRROR_TOKEN", job.get("env", {}))
                    access = "write" if (name, key) == ("release", "publish") else "read"
                    expected = {"contents": access}
                    if name == "release" and key in {"probe_upload", "probe_download"}:
                        expected["id-token"] = "write"
                    self.assertEqual(job.get("permissions", flow["permissions"]), expected)
                    for step in job.get("steps", []):
                        action = step.get("uses", "").partition("@")[0].lower()
                        self.assertNotEqual(action, "actions/create-github-app-token")
                        self.assertNotIn("private-key", step.get("with", {}))
                        self.assertNotIn("MIRROR_TOKEN", step.get("env", {}))

    def test_shared_policy_declares_target_and_direction(self) -> None:
        text = self.read(SYNC)
        for phrase in (
            "项目路径和实际工作树",
            "目标仓库及已核实的远端 URL",
            "来源分支、目标分支",
            "同步方向",
            "项目特有的仓库角色",
        ):
            self.assertIn(phrase, text)

    def test_shared_policy_has_stop_conditions(self) -> None:
        text = self.read(SYNC)
        for phrase in (
            "工作区有未提交、未暂存或未跟踪内容",
            "目标不明、同步方向不明",
            "凭据、访问参数、私有配置",
            "分叉、脏工作树",
            "权限不足",
            "停止",
        ):
            self.assertIn(phrase, text)

    def test_shared_policy_restricts_writes(self) -> None:
        text = self.read(SYNC)
        for phrase in (
            "只允许以下条件同时满足",
            "快进关系可以由提交图证明",
            "不强推",
            "不改保护规则",
            "不要覆盖未提交内容",
            "禁止使用强制重置",
            "不要创建凭据",
        ):
            self.assertIn(phrase, text)

    def test_shared_policy_has_state_and_failure_report(self) -> None:
        text = self.read(SYNC)
        for phrase in (
            "本地 SHA、远端 SHA",
            "共同基点、ahead 和 behind",
            "已执行的只读检查",
            "停止原因和保留的现场",
            "需要用户或项目维护者确认的下一步",
        ):
            self.assertIn(phrase, text)

    def test_existing_workflows_reference_shared_policy(self) -> None:
        self.assertIn("remote-branch-sync", self.read(PR_TO_RELEASE))
        self.assertIn("remote-branch-sync", self.read(IMPLEMENT))
        self.assertIn("remote-branch-sync", self.read(REVIEW))
        self.assertIn("remote-branch-sync", self.read(LEDGER))

    def test_shared_policy_has_no_background_sync_claim(self) -> None:
        text = self.read(SYNC)
        self.assertIn("不是定时任务、后台 watcher 或持续同步服务", text)
        self.assertNotIn("自动执行 fetch", text)
        self.assertNotIn("自动执行 push", text)

    def test_local_baseline_and_project_authorization_are_separate(self) -> None:
        implementation = self.read(IMPLEMENT)
        self.assertIn("仅本地开发不推送", implementation)
        self.assertIn("只读审查不更改本地引用", implementation)
        self.assertIn("git fetch --no-tags <组织远端> refs/heads/main", implementation)
        self.assertIn("'refs/tags/*:refs/tags/*'", implementation)
        self.assertIn("同名不同对象时停止", implementation)
        release = self.read(PR_TO_RELEASE)
        self.assertIn("其他项目只按已确认的策略和任务范围执行", release)
        self.assertIn("实际合并 SHA", release)
        for path, workflow in ((IMPLEMENT, implementation), (PR_TO_RELEASE, release)):
            with self.subTest(skill=path.parent.name):
                self.assertIn("shiyi-work", workflow)
                self.assertIn("shiyi-log", workflow)
                self.assertIn("个人 main 写入授权", workflow)

    def test_three_way_sync_verifies_the_source_and_both_targets(self) -> None:
        text = self.read(SYNC)
        for phrase in (
            "fetch 和 push URL",
            "分别从组织和个人远端",
            "git fetch --no-tags <远端> refs/heads/main",
            "实际合并 SHA",
            "git merge-base --is-ancestor <M> <O>",
            "分别取 L 和 P",
            "git merge-base --is-ancestor <X> <O>",
            "git merge-base --is-ancestor <O> <X>",
            "git worktree list --porcelain",
            "git merge --ff-only --no-overwrite-ignore <O>",
            "明确授权更新个人 main",
            "git push --no-follow-tags <个人远端> <O>:refs/heads/main",
            "不绕过分支保护",
            "保留各方独有提交",
            "一方受阻、另一方已更新时记为部分完成",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_sync_commands_exclude_unsafe_defaults(self) -> None:
        text = self.read(SYNC)
        self.assertNotIn("git merge --ff-only <O>", text)
        self.assertNotIn("git push <个人远端> <O>:refs/heads/main", text)
        self.assertIn("push.followTags", text)
        self.assertIn("忽略文件", text)

    def test_pinned_target_is_checked_before_either_write(self) -> None:
        text = self.read(SYNC)
        baseline, targets = text.split("### 分别判断两个目标", 1)
        self.assertIn("指定完整 SHA", baseline)
        self.assertIn("O 与指定 SHA 不一致时停止", baseline)
        self.assertNotIn("同步目标仍是本次获取的 O", text)
        self.assertIn("每次写入前", targets)
        self.assertIn("不得改用新的 O", targets)
        for path in (IMPLEMENT, PR_TO_RELEASE, REPORT):
            with self.subTest(path=path):
                document = self.read(path)
                self.assertIn("指定 SHA", document)
                self.assertIn("跟随组织最新 main", document)

    def test_only_a_strict_ancestor_can_fast_forward(self) -> None:
        text = self.read(SYNC)
        header = "| X 是 O 的祖先 | O 是 X 的祖先 | 目标状态 | 允许动作 |"
        self.assertIn(header, text)
        table = text.split(header, 1)[1].strip().split("\n\n", 1)[0]
        rows = [
            tuple(value.strip() for value in line.strip("|").split("|"))
            for line in table.splitlines()[1:]
        ]
        self.assertCountEqual(
            rows,
            [
                ("是", "是", "相同", "无需更新"),
                ("是", "否", "落后", "仅快进"),
                ("否", "是", "领先", "停止"),
                ("否", "否", "分叉", "停止"),
            ],
        )

    def test_report_separates_merge_inclusion_from_tip_equality(self) -> None:
        text = self.read(SYNC)
        self.assertIn("references/sync-report.md", text)
        self.assertIn("git ls-remote <远端> refs/heads/main", text)
        self.assertIn("git rev-parse --verify refs/heads/main", text)
        self.assertIn("git merge-base --is-ancestor <M> <X>", text)
        report = self.read(REPORT)
        for target in ("shiyi-work 组织 main", "本地 main", "shiyi-log 个人 main"):
            with self.subTest(target=target):
                self.assertIn(f"| {target} |", report)
        self.assertIn("实际 SHA", report)
        self.assertIn("是否包含实际合并 SHA", report)
        self.assertIn("是否与组织 main 同 SHA", report)
        for document in (text, report):
            self.assertIn("O = L = P", document)
            self.assertIn("待核实", document)

    def test_every_v2_main_update_syncs_before_optional_release(self) -> None:
        text = self.read(PR_TO_RELEASE)
        stages = [
            "确认基线",
            "固定来源与组织 PR",
            "核验组织侧 CI",
            "按审批和保护规则合并",
            "同步主分支并清理功能分支",
            "按需发布与镜像",
        ]
        headings = [line[3:] for line in text.splitlines() if line.startswith("## ")]
        self.assertEqual([title for title in headings if title in stages], stages)
        self.assertIn("不补做未授权的写入", text)
        sync = text.split("## 同步主分支并清理功能分支", 1)[1].split("## 按需发布与镜像", 1)[0]
        self.assertIn("每次组织 main 更新即自动快进个人 main，无需等待发版", sync)
        self.assertIn("每次组织 main 更新后自动跟随组织最新 main", self.read(SYNC))
        self.assertIn("仅授权本地同步时只处理本地", sync)
        self.assertIn("没有镜像则跳过镜像步骤", text)
        self.assertNotIn("仅在发布核验通过后回同步", text)
        self.assertIn("重新 fetch 组织和个人 main", sync)
        self.assertIn("组织最新提交 O 包含 M", sync)
        self.assertIn("压缩或变基合并后个人 main 可能分叉", sync)

    def test_cleanup_requires_verified_merged_head_and_unused_branch(self) -> None:
        release = self.read(PR_TO_RELEASE)
        merge = self.read(PR_MERGE)
        for phrase in ("PR 合并时的源 SHA", "无后续改动", "worktree 占用", "无法确认则保留", "不得清理 main"):
            self.assertIn(phrase, release)
        for phrase in ("merged PR record and original source SHA", "no subsequent changes",
                       "no other PR or worktree", "Never delete a main branch"):
            self.assertIn(phrase, merge)

    def test_organization_candidate_preserves_personal_main(self) -> None:
        text = self.read(PR_TO_RELEASE)
        for phrase in (
            "`shiyi-log/<repo>:main` 为来源 H",
            "`shiyi-work/<repo>:main` 为目标 B",
            "合并前不做组织到个人的回同步",
            "从 H 原样创建独立候选分支",
            "完整 SHA 必须等于 H",
            "回读 head 和 base 的仓库、分支及 SHA",
            "不得擅自改变 PR 来源、覆盖已有分支或直推组织 main",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_feature_branch_is_default_and_personal_main_is_opt_in(self) -> None:
        route = self.read(PR_TO_RELEASE).split("## 固定来源与组织 PR", 1)[1].split("\n## ", 1)[0]
        default, exception = route.split("**指定来源**", 1)
        self.assertIn("`shiyi-log/<repo>:<功能分支>` 为来源 H", default)
        self.assertIn("`shiyi-work/<repo>:main` 为目标 B", default)
        self.assertIn("仅当用户明确指定个人 main 交付且项目允许", exception)
        self.assertNotIn("优先使用个人 main", route)
        self.assertIn("新 PR 默认创建为草稿", route)
        self.assertIn("git push --no-follow-tags <个人远端> <H>:refs/heads/<功能分支>", route)
        self.assertIn("不联网查询 PR", self.read(IMPLEMENT))
        self.assertIn("The default PR source is the `shiyi-log` personal feature branch", self.read(PR_MERGE))

    def test_feature_push_requires_every_affected_pull_request(self) -> None:
        section = self.read(PR_TO_RELEASE).split("### 推送前检查所有关联 PR", 1)[1].split("\n### ", 1)[0]
        self.assertLess(section.index("按来源仓库和分支查全"), section.index("再按目标仓库和分支定位"))
        self.assertIn("包含草稿", section)
        self.assertIn("所有分页", section)
        self.assertIn("新 H 与该目标的 B 单独审查", section)
        self.assertIn("all open PRs sharing the source repository and branch", self.read(PR_MERGE))
        table = section.split("| 同一来源分支的开放 PR | 本次推送 |", 1)[1].strip().split("\n\n", 1)[0]
        rows = [tuple(cell.strip() for cell in row.strip("|").split("|")) for row in table.splitlines()[1:]]
        self.assertCountEqual(rows, [
            ("无关联 PR，或所有关联 PR 均已获准且满足前置要求", "继续核验"),
            ("任一关联 PR 缺少授权或前置审查", "停止"),
            ("无法查全关联 PR 或核实其要求", "停止"),
        ])
        self.assertIn("`feature/export` 同时指向 `main` 和 `release`", section)

    def test_ready_pr_creation_is_between_the_two_reviews(self) -> None:
        section = self.read(PR_TO_RELEASE).split("### 创建和更新 PR", 1)[1].split("\n## ", 1)[0]
        steps = ["前置独立审查", "创建就绪 PR", "回读 head 和 base", "核验该 PR 上的机器人检查"]
        positions = [section.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn("直接就绪时也须先满足下文的审查顺序", section)

    def test_verified_target_is_used_throughout_merge_and_sync(self) -> None:
        merge = self.read(PR_MERGE)
        flow = merge.split("## Check and merge the target PR", 1)[1]
        for step in ("Read the PR from R", "merging into R:T", "Verify that R:T contains that commit",
                     "git fetch --no-tags <remote-for-R> refs/heads/<T>", "local target branch T"):
            self.assertIn(step, flow)
        self.assertNotIn("refs/heads/main", flow)
        self.assertNotIn("`shiyi-work`", flow)
        self.assertIn("`acme/service:develop`", flow)
        self.assertIn("`refs/heads/develop`", flow)
        self.assertIn("以下三方 main 核验仅适用于", self.read(PR_TO_RELEASE))

    def test_draft_transition_precedes_ready_only_checks(self) -> None:
        flow = self.read(PR_MERGE).split("### PR state and checks", 1)[1]
        self.assertIn("A status-only request must leave the draft unchanged", flow)
        self.assertIn("If authorization is missing, stop", flow)
        steps = (
            "user authorized making it ready",
            "pre-readiness independent review and automation preflight",
            "Recheck the head and base SHAs",
            "mark the draft ready",
            "verify its ready state and both SHAs",
            "checks triggered by `ready_for_review`",
            "Complete reviews and CI",
            "confirm that it is open and ready",
        )
        positions = [flow.index(step) for step in steps]
        self.assertEqual(positions, sorted(positions))

    def test_independent_review_precedes_the_same_head_app_check(self) -> None:
        for skill, heading, reviewer, active, ready, rerun in (
            (PR_TO_RELEASE, "独立审查顺序", "未参与实现", "向已有 PR 推送新候选之前",
             "草稿转为就绪", "完成时间或服务日志"),
            (PR_MERGE, "Reviews", "did not implement", "before pushing it",
             "marking a draft ready", "completion timestamp or service logs"),
        ):
            with self.subTest(skill=skill.parent.name):
                section = self.read(skill).split(f"## {heading}\n", 1)[1].split("\n## ", 1)[0]
                steps = [line for line in section.splitlines() if line.startswith(("1. ", "2. "))]
                self.assertEqual(len(steps), 2)
                for phrase in (reviewer, active, ready):
                    self.assertIn(phrase, steps[0])
                for phrase in ("Shiyi PR Agent", "PR Agent - Review", "6141786", rerun):
                    self.assertIn(phrase, steps[1])
                self.assertIn("同一 H" if skill == PR_TO_RELEASE else "same head", steps[1])

    def test_merge_only_verifies_the_candidate_without_expanding_scope(self) -> None:
        merge = self.read(PR_MERGE)
        self.assertIn("仅合并已有 PR 时交给 `pr-merge`", self.read(PR_TO_RELEASE))
        self.assertIn("Do not infer merge authorization", merge)
        self.assertIn("does not authorize creating a replacement PR or pushing code", merge)
        self.assertIn("Successful checks on the personal repository alone do not satisfy", merge)
        self.assertIn("If the head or base changed", merge)
        self.assertIn("bind the operation to the verified head SHA", merge)
        self.assertIn("actual merged SHA for squash and rebase merges", merge)
        self.assertIn("synchronize main after each merge without waiting for a release", merge)
        self.assertIn("Default to Squash Merge", merge)
        self.assertIn("independent Codex review of the latest diff", merge)
        self.assertIn("Missing, skipped, timed-out or stale results do not count as success", merge)

    def test_merge_only_keeps_runner_preflight_and_sync_guards(self) -> None:
        merge = self.read(PR_MERGE)
        checks, sync = merge.split("## Synchronize the target branch and clean up", 1)
        self.assertIn("Before triggering a check", checks)
        self.assertIn("self-hosted runner checks", checks)
        self.assertIn("inspect read-only", checks)
        self.assertIn("A pinned SHA must equal O exactly", sync)
        self.assertIn("stop if either moved", sync)
        self.assertIn("Other projects follow their own policy", sync)
        self.assertIn("If the mirror is ahead or diverged, stop and report", sync)
        for path in (IMPLEMENT, PR_MERGE):
            with self.subTest(skill=path.parent.name):
                text = self.read(path)
                self.assertIn("--no-follow-tags", text)
                self.assertIn("git merge --ff-only --no-overwrite-ignore", text)

    def test_shared_runner_requires_trust_before_trigger(self) -> None:
        text = self.read(PR_TO_RELEASE)
        baseline = text.split("## 固定来源与组织 PR", 1)[0]
        self.assertIn("首次写入前检查两端工作流及外部自动化", baseline)
        self.assertIn("副作用不明或超出授权时停在只读核查", baseline)
        for phrase in (
            "组织共享权限不代表个人 fork 有权使用",
            "未受信任的代码不得进入有权限的自托管 Runner",
            "容器镜像、依赖、凭据权限、挂载和网络隔离",
            "复制到组织分支不会改变信任状态",
            "run 与 job、实际 Runner 和组",
            "实际检出 SHA 和树",
            "当前 PR、H、B 及队列批次",
            "不能替代必需的 PR 检查",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_failed_or_stale_checks_block_merge(self) -> None:
        text = self.read(PR_TO_RELEASE)
        for phrase in (
            "仅对确认的瞬时故障在授权内有限重试",
            "保留 PR 并停止合并",
            "重跑适用检查并复核审批",
            "绑定预期 head SHA",
            "不绕过失败检查或分支保护",
            "禁止重复合并",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_release_requires_known_rules_and_remote_evidence(self) -> None:
        text = self.read(PR_TO_RELEASE)
        self.assertNotIn("变更性质和兼容性选择版本", text)
        self.assertIn("不猜版本或发布目标", text)
        release = text.split("## 按需发布与镜像", 1)[1].split("## ", 1)[0]
        for phrase in (
            "仅在任务包含发版或已有明确发布策略时执行",
            "每个目标平台只构建一次",
            "指向不同提交时停止并报告冲突",
            "先查远端状态再决定是否重试",
            "标签剥离后的提交",
            "比对校验值",
            "发布失败或证据不足时停止版本镜像",
            "保留附注及签名",
            "同名不同对象时停止并告警",
            "禁止二次构建",
            "不覆盖已发布附件",
            "镜像失败不撤销组织发布",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, release)
        order = [
            "锁定已验证的组织 main 完整提交 SHA",
            "执行发布前测试",
            "生成附件清单和 SHA256 校验文件",
            "创建版本标签",
            "先创建组织 Release 草稿",
            "逐文件 SHA256 后再发布",
            "组织发布成功后",
            "同步原始 Git Tag",
            "创建个人 Release 草稿",
            "回读双方版本",
        ]
        positions = [release.index(phrase) for phrase in order]
        self.assertEqual(positions, sorted(positions))


if __name__ == "__main__":
    unittest.main()
