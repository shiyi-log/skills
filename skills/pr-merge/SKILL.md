---
name: pr-merge
description: "Merge an existing PR after verifying the source, target, independent reviews, CI and branch protection. Use for requests such as “合并这个 PR”, “把 PR #123 合并” or “检查通过后合并”. Review-only or status-only requests do not authorize merging."
---

# PR Merge

## Trigger and scope

Use this skill when the user requests merging an existing PR identified by a link, number, or unambiguous conversation context. A merge-only request starts at that PR's current stage and reuses completed reviews and checks that remain valid for the current candidate.

A request to inspect mergeability, review code, explain a merge method, or report CI status authorizes only that requested work. Do not infer merge authorization from it. If the PR cannot be identified uniquely, resolve its identity before making changes.

An authorized merge covers the required reviews and checks, remote merge, and result verification. Honor existing project authorization for synchronization and cleanup. Creating a PR, changing code, committing, pushing a feature branch, publishing a release, or deploying requires authorization for those stages. For multi-stage delivery, retain existing authorization and follow the calling `pr-to-release` skill. Under the V2.0 policy, synchronize main after each merge without waiting for a release. Tag and Release mirroring follows successful publication as a separate step.

## Standard development and PR route

Resolve the target repository R and base branch T from the requested PR, user authorization and project policy. Use the same R and T for PR lookup, protection rules, reviews, checks, merge, result verification and any authorized synchronization. Stop on a mismatch. Other projects may use a different owner or base, for example `acme/service:develop`.

The following route applies only to projects pairing `shiyi-log` with `shiyi-work`. Here R is the verified `shiyi-work` repository and T is `main`.

**`shiyi-work` organization main branch → Mac mini local development → `shiyi-log` personal feature branch → PR into `shiyi-work` → organization review and CI → merge into the `shiyi-work` organization main branch.**

- Start development from the latest organization main branch and fetch its tags without overwriting conflicting tags. Apply the `remote-branch-sync` checks below. For an existing PR, inspect its actual commits without recreating branches. Preserve local changes and commits. If the base has diverged or cannot be updated safely, report the state and resolve it before creating the feature branch.
- Create the feature branch from that organization base. For an authorized feature push to `shiyi-log`, use `--no-follow-tags` with a single branch refspec. Before a push, enumerate all open PRs sharing the source repository and branch across all targets, including drafts. Check authorization and required pre-push reviews for each base. Stop if any are missing or the set cannot be verified. Do not push feature commits to the organization repository's protected main branch.
- The default PR source is the `shiyi-log` personal feature branch. Use a different source, including personal main, only if the user explicitly specifies it and the project permits it. Verify the exact approved source throughout the review. Its base is the `shiyi-work` organization main branch. Verify source owner/repository, branch, and head SHA as well as organization base owner/repository and branch. Resolve actual repository identities and Git remote URLs. Names such as `origin` and `upstream` do not establish ownership.
- Run review, CI, mergeability, and merge operations in the organization repository's PR context. Associate independent review with that organization PR and target branch. Successful checks on the personal repository alone do not satisfy organization PR checks.
- If an existing PR uses a different route, report the specific mismatch and resolve it within the authorized scope before merging. A merge-only request does not authorize creating a replacement PR or pushing code to correct the route.

## Reviews

Read the verified target repository's instructions, including applicable `AGENTS.md`, and its current protection and review requirements. In a multi-stage task, load these requirements before publishing a candidate or changing a draft's readiness.

For every PR, require an independent Codex review of the latest diff against its actual base. Author self-review cannot substitute for it. Track PR Agent and CI in parallel. For PRs targeting the `shiyi-work` organization's default branch with `PR Agent - Review` required, complete two independent reviews in this order.

1. Have a Codex agent that did not implement the change review the exact candidate head SHA against the exact `shiyi-work` base SHA. For an active PR, review the new commit locally before pushing it. Resolve blocking findings within the authorized scope and repeat the review after changes. Complete this review before opening a ready PR, pushing a new candidate to an active PR, or marking a draft ready.
2. Wait for `PR Agent - Review` from **Shiyi PR Agent** (GitHub App ID `6141786`) on the organization PR's same head. Confirm its conclusion satisfies the GitHub requirement. If the PR Agent review preceded the independent review, use the configured retrigger path. Verify the new completion for the current head using its completion timestamp or service logs, since the App can reuse the check ID.

Record both reviews in order with the PR, head and base SHAs, completion times, provider and conclusions before merging. Inspect actual findings. Favorable text cannot override a failed check. Reuse existing review evidence only when it satisfies these requirements for the current candidate. Write the independent review summary and findings in Simplified Chinese, retaining paths, identifiers, and quoted errors. For each supported finding, include the file and line, trigger, observable impact, concrete fix, and focused validation or regression case when applicable. Distinguish confirmed findings from validation gaps.

## Check and merge the target PR

### Preflight for every merge

Before triggering a check, rerun, approval, draft transition or merge, inspect both repositories' workflows and external automation. Identify which events trigger builds, notifications, publication, deployment or other writes. Stop before causing any side effect outside the authorized scope.

For self-hosted runner checks, verify the actual workflow and dependencies, candidate origin and trust, allowed repositories and runner groups, effective token permissions, secret access, isolation of mounts and network, and required approvals. Never run untrusted code on a privileged runner or relax trust settings to start a job. If these prerequisites are unclear, inspect read-only and report the blocker.

These checks apply even when this skill is installed alone. When available, also consult “确认基线” and “核验组织侧 CI” in `pr-to-release`.

### PR state and checks

1. **Establish current state.** Read the PR from R. Verify both the approved source repository and branch and the exact base R:T. Inspect the local worktree when available and preserve unrelated changes and commits. Record the current head and base SHAs. If already merged, verify its recorded result and continue only with authorized remaining stages. A closed, unmerged PR is not a completed merge. Resolve its state within the authorized scope before proceeding.
2. **Handle drafts before waiting for checks.** A status-only request must leave the draft unchanged. For a draft, verify that the user authorized making it ready, either explicitly or as part of the requested delivery. If authorization is missing, stop and report the draft blocker. Complete the required pre-readiness independent review and automation preflight first. Recheck the head and base SHAs, then mark the draft ready. Refresh the PR and verify its ready state and both SHAs before waiting for checks triggered by `ready_for_review`. If either SHA changed, repeat the applicable reviews for the new pair. Never merge a draft.
3. **Complete reviews and CI.** Use the target PR's automatic checks and trigger applicable workflows when required. Verify that runs belong to this PR's current head, generated test merge, or merge-queue candidate. Follow fork-workflow approval requirements without changing workflow trust settings merely to make CI run. Watch required and applicable checks, review requirements, and mergeability. Inspect comment-only reviews and resolve blocking findings. Missing, skipped, timed-out or stale results do not count as success. Diagnose failures and use bounded retries for transient failures. After a new candidate is pushed under an authorized delivery task, repeat independent review, PR Agent review and applicable checks. If code fixes fall outside the task, report the specific blocker.
4. **Refresh and merge.** Immediately before merging into R:T, refresh the PR in R and confirm that it is open and ready, the source and target are unchanged, the head is the one reviewed and checked, and current requirements are satisfied. If the head or base changed, repeat the applicable reviews and checks for the new pair. Default to Squash Merge unless the user, project policy or merge queue specifies otherwise. Always bind the operation to the verified head SHA where supported. Follow branch protection and the merge queue. Do not bypass required reviews, checks, or the queue. Continue monitoring an enqueued or pending merge until it reaches a terminal state or a concrete blocker prevents progress.
5. **Verify the remote result.** Read back the merged state and actual merged commit from the PR in R. Verify that R:T contains that commit. Use the actual merged SHA for squash and rebase merges. If a merge write times out or has an ambiguous result, read the PR state in R before retrying.

## Synchronize the target branch and clean up

When synchronization is authorized, verify the remote URLs, repository identities, branch protections, worktree ownership, local changes and untracked files before writing. Stop the affected operation on ambiguity, dirty worktrees or sensitive content. Apply `remote-branch-sync` when available. If project-specific requirements cannot be verified, stop the affected step. Fetch the verified base R:T even when `origin` points elsewhere. Substitute the verified remote for R and the actual branch name for T in `git fetch --no-tags <remote-for-R> refs/heads/<T>`. Read the full SHA O from `FETCH_HEAD` immediately after a successful fetch. For `acme/service:develop`, fetch `refs/heads/develop` from `acme/service` and update only local `develop`. A pinned SHA must equal O exactly. Follow the latest target only when authorized by existing policy or by the user. Recheck the source and destination before each write and stop if either moved.

For post-merge synchronization, verify that O contains the actual merged SHA. When asked to sync just this merge, pin that SHA and stop if O has advanced. Under V2.0, each organization main update authorizes a fast-forward of the verified personal mirror. Check the existing sync job first and use an authorized equivalent if missing. Serialize updates, compare both tips, and fast-forward only a strict ancestor without pushing tags. If the mirror is ahead or diverged, stop and report. Respect required checks and approvals. Recheck both tips and revalidate any newer organization tip before continuing. Other projects follow their own policy. Skip mirroring when there is no mirror.

Safely return to the local target branch T after the merge. If it is strictly behind, locate its clean owning worktree with `git worktree list --porcelain` and run `git merge --ff-only --no-overwrite-ignore <O>` there. Stop on ignored-file collisions. For an unchecked branch, verify it is unused and guard an atomic fast-forward with the expected old SHA. Do not create a missing branch without authorization. Preserve local commits when ahead or diverged. Verify inclusion with `git merge-base --is-ancestor <actual-merged-sha> <local-target-branch>` and record the local tip. If local verification is unavailable, report it as pending.

For authorized cleanup under V2.0, verify the merged PR record and original source SHA, including after a squash merge. Delete only this task's local and personal feature branches if they still point to that SHA at deletion time, no subsequent changes exist, and no other PR or worktree uses them. Preserve them on uncertainty. Never delete a main branch.

## Report verified outcomes

Report the PR link, source repository and branch, target repository R and branch T, reviewed head SHA, review and CI outcomes, actual merged SHA, and local target-branch tip, synchronization blocker or unrequested status. Disclose any merge-method choice inferred from repository settings. Identify each unfinished stage and its concrete blocker. Stop after merging and synchronization when those are the only requested stages.
