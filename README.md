# 中文开发技能集

当前分支收录了 16 个可独立安装的中文 Codex 技能。每个目录都有一份 `SKILL.md`，可以先读流程，再选择要安装的技能。

[v0.1.0](https://github.com/shiyi-log/skills/releases/tag/v0.1.0) 包含首批 12 个技能。以下 4 个技能为后续新增，使用时请从当前分支的 `skills/` 目录复制完整的技能目录。

| 新增技能 | 可以直接尝试的请求 |
| --- | --- |
| [bug-reproduction](skills/bug-reproduction/SKILL.md) | 用最少的操作复现快速切换筛选条件后列表显示旧结果的问题，给出对照组和回归断言。 |
| [api-contract-check](skills/api-contract-check/SKILL.md) | 接口的默认分页从 50 条改为 20 条，检查旧客户端会不会提前停止翻页。 |
| [async-job-reliability](skills/async-job-reliability/SKILL.md) | 对照源事件、消费断点和送达记录，列出重启后漏发的通知。先不要重发。 |
| [skill-release-check](skills/skill-release-check/SKILL.md) | 核对本次准备发布的技能清单，在临时目录里验证每个技能能否单独安装。 |

## 先试一次项目审查

从 [Releases](https://github.com/shiyi-log/skills/releases) 下载并解压 `skills-v0.1.0.zip`，将其中的 `skills/project-review` 整个目录复制到 `$CODEX_HOME/skills/`（默认 `~/.codex/skills/`）。保留目录结构，最终应有 `~/.codex/skills/project-review/SKILL.md`。遇到同名目录时，先比较已有内容，保留自己的修改。

如果使用 Codex 自带的技能安装器，也可以在 macOS 或 Linux 终端执行以下命令。两种安装方式任选一种。

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/skills/.system/skill-installer/scripts/install-skill-from-github.py" \
  --repo shiyi-log/skills --ref v0.1.0 --path skills/project-review
```

在新的 Codex 会话中打开待审查的仓库，输入下面的请求。

> 请使用 $project-review 对比当前分支与 main，重点检查订单重复提交是否会重复扣减库存。列出触发条件、代码位置和回归测试建议，先不要修改文件。

## v0.1.0 的技能

点击技能名可查看完整说明。使用安装命令时，把 `--path` 后的目录换成 `skills/技能名`。要一次安装多个技能，可以在 `--path` 后列出多个目录，用空格分隔。

| 技能 | 适用任务 |
| --- | --- |
| [chinese-code-comments](skills/chinese-code-comments/SKILL.md) | 用中文写代码注释、提交信息和 PR 说明，保留工具指令和许可文本 |
| [implement-and-commit](skills/implement-and-commit/SKILL.md) | 实现并验证需求，单独提交本次改动，保留其他工作 |
| [project-review](skills/project-review/SKILL.md) | 审查项目、工作区或 PR，按影响列出可复核的问题 |
| [project-acceptance](skills/project-acceptance/SKILL.md) | 核对页面、接口、数据与外部结果，填写[验收记录](skills/project-acceptance/references/report.md) |
| [project-ledger](skills/project-ledger/SKILL.md) | 维护里程碑、API、版本与证据，附[台账模板](skills/project-ledger/references/ledger-schema.md) |
| [pr-to-release](skills/pr-to-release/SKILL.md) | 跟踪 PR 审查、合并、分支同步和版本发布，核对标签与附件 |
| [production-deployment](skills/production-deployment/SKILL.md) | 制定上线方案，核对备份、数据迁移、分批切换和回滚条件 |
| [docker-management](skills/docker-management/SKILL.md) | 比对 Compose 配置和运行实例，排查容器重建后的挂载与数据问题 |
| [local-port-management](skills/local-port-management/SKILL.md) | 核对本机端口归属、监听状态和代理配置，处理启动冲突 |
| [resource-registration](skills/resource-registration/SKILL.md) | 登记虚拟机、容器、卷和目录，核对共享归属与活跃时长 |
| [vue-vben-admin](skills/vue-vben-admin/SKILL.md) | 开发 Vben 后台的菜单、权限、表格和编辑弹窗，验证交互 |
| [django-best-practices](skills/django-best-practices/SKILL.md) | 检查 Django 查询、并发写入和历史数据迁移 |

## 检查当前分支

仓库自带[发布前检查脚本](skills/skill-release-check/scripts/check_skills.py)。在项目根目录使用独立的 Python 3.10 或更新版本环境，运行以下命令。

```sh
python3 -m pip install -r skills/skill-release-check/scripts/requirements.txt
python3 skills/skill-release-check/scripts/check_skills.py skills --index README.md --require-ui
python3 -m unittest discover -s tests
```

前两步会安装检查器依赖并核对技能入口、界面字段、文档引用和索引。最后一步运行检查器的回归测试。使用其他技能时无需安装这些依赖。

## 使用范围

技能提供工作步骤和判定依据。执行测试、操作 Docker 或发布版本时，仍需目标项目的工具、环境和对应授权。

例如，想确认一笔订单是否只通知一次，可以让 `$project-review` 检查重复请求经过哪些写入和队列，再让 `$project-acceptance` 在测试环境对照订单号核对实际送达次数。只有本地队列记录时，应保留接收端尚未验证的说明。

## 许可证

本仓库采用 [MIT 许可证](LICENSE)。
