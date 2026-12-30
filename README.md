# 中文开发技能集

`v0.5.2` 收录了 28 个可按目录安装的 Codex 技能，覆盖项目建设、代码审查、业务核对、版本发布和日常运维。随包提供的本地技能管理控制台支持检索、启停、编辑、版本对比、备份和恢复。每个目录都有一份 `SKILL.md`，可以先读流程，再选择要安装的技能。

## 本版更新

- 控制台在保存和恢复前核对本地改动，遇到冲突时提示重新载入或检查备份。
- 版本对比包含空目录和文件权限。新备份校验目录结构、权限和文件内容，旧备份仍按原清单核验。
- 技能开关按配置顺序判断状态，保留按路径启用的例外。发布检查会提示无法随包迁移的本机绝对路径。

## 本地技能管理控制台

从 [v0.5.2 正式版](https://github.com/shiyi-log/skills/releases/tag/v0.5.2) 下载 `skills-v0.5.2.zip` 和 `SHA256SUMS`。在下载目录执行 `shasum -a 256 -c SHA256SUMS`（Linux 可使用 `sha256sum -c SHA256SUMS`），校验通过后完整解压。请保留 `RELEASE.json`、`skills/` 和 `console/` 的相对位置。

- **macOS**　安装 Python 3.12 或 uv 后，双击根目录的 [启动技能控制台.command](启动技能控制台.command)。首次安装依赖可能需要联网。
- **手动启动**　参见[控制台说明](console/README.md)。默认地址为 [127.0.0.1:8428](http://127.0.0.1:8428/)，只允许本机访问。
- **数据范围**　控制台管理当前用户的技能目录。正式版技能用于对比，启动不会把 28 个技能自动安装到本机。使用开关和主动刷新需要本机 Codex CLI。

## 安装技能

从 [Releases](https://github.com/shiyi-log/skills/releases) 下载并解压 `skills-v0.5.2.zip`，从解压后的 `skills-v0.5.2/skills/` 目录中选择需要的技能，将各自的完整目录复制到 `$CODEX_HOME/skills/`（默认 `~/.codex/skills/`）。如有同名目录，先比较内容并保留本地修改。

如果使用 Codex 自带的技能安装器，可以在 macOS 或 Linux 终端执行下面的命令。把 `--path` 后的目录换成需要安装的技能，也可以一次列出多个目录。

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/skills/.system/skill-installer/scripts/install-skill-from-github.py" \
  --repo shiyi-log/skills --ref v0.5.2 --path skills/project-review
```

在新的 Codex 会话中打开待审查的仓库，输入下面的请求。

> 请使用 $project-review 对比当前分支与 main，重点检查订单重复提交是否会重复扣减库存。列出触发条件、代码位置和回归测试建议，先不要修改文件。

## 从开发到合并

完整协作流程会交叉读取以下四个技能。首次安装时可一起安装。升级时先将已有同名目录备份到技能目录外，再安装需要更新的技能。

```sh
python3 "${CODEX_HOME:-$HOME/.codex}/skills/.system/skill-installer/scripts/install-skill-from-github.py" \
  --repo shiyi-log/skills --ref v0.5.2 \
  --path skills/implement-and-commit skills/pr-to-release skills/pr-merge skills/remote-branch-sync
```

在 `shiyi-log` 和 `shiyi-work` 协作的项目中，默认从组织 main 建个人功能分支，向组织 main 开草稿 PR。组织要求 Shiyi PR Agent 时，先由未参与实现的 Codex 代理审查候选，再核对组织 PR 上同一提交的机器人检查和 CI。其他项目按各自的仓库角色和保护规则执行。

- 仅合并已有 PR 时使用 `$pr-merge`，给出仓库和 PR 编号。只问能否合并时仅检查状态。
- 从提交、推送到合并发布时使用 `$pr-to-release`。采用 V2.0 时，每次组织 main 更新即快进个人 main，不等待发版。发布成功后再复制原始标签、发布说明和附件。其他项目沿用已确认的授权和镜像策略。
- 缺少配套技能时保留可核实的结果，不能跳过必需审查或同步保护。

## v0.5.2 的技能

### 开发与协作

| 技能 | 适用任务 |
| --- | --- |
| [chinese-code-comments](skills/chinese-code-comments/SKILL.md) | 用中文写代码注释、提交信息和 PR 说明，保留工具指令和许可文本 |
| [implement-and-commit](skills/implement-and-commit/SKILL.md) | 核对开发基线，在功能分支验证并单独提交本次改动 |
| [project-initialization](skills/project-initialization/SKILL.md) | 保留现有原型，补齐启动入口和文档，验证新用户能在干净目录里运行首个流程 |
| [dependency-upgrade](skills/dependency-upgrade/SKILL.md) | 升级日期库，解释锁文件中的连带变化，验证旧数据和时区转换 |
| [vue-vben-admin](skills/vue-vben-admin/SKILL.md) | 开发 Vben 后台的菜单、权限、表格和编辑弹窗，验证交互 |
| [django-best-practices](skills/django-best-practices/SKILL.md) | 检查 Django 查询、并发写入和历史数据迁移 |

### 项目管理与质量

| 技能 | 适用任务 |
| --- | --- |
| [project-review](skills/project-review/SKILL.md) | 审查项目、工作区或 PR，按影响列出可复核的问题 |
| [project-acceptance](skills/project-acceptance/SKILL.md) | 核对页面、接口、数据与外部结果，填写验收记录 |
| [project-ledger](skills/project-ledger/SKILL.md) | 维护里程碑、API、版本与证据，附台账模板 |
| [database-migration-check](skills/database-migration-check/SKILL.md) | 用旧版数据验证回填，模拟并发写入和中断续跑，检查空值和汇总数是否保持原意 |
| [upgrade-rollback-test](skills/upgrade-rollback-test/SKILL.md) | 在隔离环境从上一版升级，新增一条业务记录后回退，检查旧版能否读取它 |
| [backup-restore-verification](skills/backup-restore-verification/SKILL.md) | 从空环境恢复数据库和附件，核对恢复点、内容摘要和业务可用时间 |
| [release-artifact-check](skills/release-artifact-check/SKILL.md) | 对照发布清单检查各平台安装包，核对版本、文件内容和实际启动结果 |

### 业务核对与故障定位

| 技能 | 适用任务 |
| --- | --- |
| [bug-reproduction](skills/bug-reproduction/SKILL.md) | 用最少的操作复现问题，给出对照组和回归断言 |
| [log-diagnosis](skills/log-diagnosis/SKILL.md) | 对齐页面、接口和任务日志，重建故障时间线，区分起因和后续报错 |
| [configuration-management](skills/configuration-management/SKILL.md) | 比较不同环境的配置来源，核对哪个值实际生效，省略敏感内容 |
| [frontend-acceptance](skills/frontend-acceptance/SKILL.md) | 在浏览器验收筛选、分页和编辑弹窗，验证失败重试及刷新后的结果 |
| [data-reconciliation](skills/data-reconciliation/SKILL.md) | 比较两份总额相同的流水，逐笔找出重复、漏记和金额差异 |
| [api-contract-check](skills/api-contract-check/SKILL.md) | 检查接口变化是否会影响旧客户端的分页和数据读取 |
| [async-job-reliability](skills/async-job-reliability/SKILL.md) | 对照源事件、消费断点和送达记录，列出重启后漏发的通知 |

### 发布与运维

| 技能 | 适用任务 |
| --- | --- |
| [pr-to-release](skills/pr-to-release/SKILL.md) | 从个人功能分支发起组织 PR，跟踪审查和 CI，合并后同步 main，按需发布并核验镜像 |
| [pr-merge](skills/pr-merge/SKILL.md) | 接续已有 PR，核对来源、目标、审查顺序和必需检查，绑定候选提交合并 |
| [remote-branch-sync](skills/remote-branch-sync/SKILL.md) | 按授权核对本地与远端分支的提交关系，只做安全快进，附[同步报告模板](skills/remote-branch-sync/references/sync-report.md) |
| [production-deployment](skills/production-deployment/SKILL.md) | 制定上线方案，核对备份、数据迁移、分批切换和回滚条件 |
| [docker-management](skills/docker-management/SKILL.md) | 比对 Compose 配置和运行实例，排查容器重建后的挂载与数据问题 |
| [local-port-management](skills/local-port-management/SKILL.md) | 核对本机端口归属、监听状态和代理配置，处理启动冲突 |
| [resource-registration](skills/resource-registration/SKILL.md) | 登记虚拟机、容器、卷和目录，核对共享归属与活跃时长 |
| [skill-release-check](skills/skill-release-check/SKILL.md) | 核对准备发布的技能清单，在临时目录中验证每个技能能否单独安装 |

## 分支同步示例

安装 `remote-branch-sync` 后，可以先只读核对同步方向和提交关系。各项目已有的分支角色、PR 审批、发布和部署规则仍然适用。

> 请使用 $remote-branch-sync 比较本地 main 和组织仓库的 main，列出双方独有的提交数，并说明本地能否快进。只做预检，不更新分支。

## 离线对账示例

按 [输入格式](skills/data-reconciliation/SKILL.md) 准备两份已对齐的 CSV，再从仓库根目录执行下面的命令。脚本只使用 Python 3.10 或更新版本的标准库，输出计数、差异类型及行号，不改动输入文件。

```sh
python3 skills/data-reconciliation/scripts/reconcile.py left.csv right.csv
```

## 发布前检查

面向 `main` 的 PR 和合并队列会触发 `Project PR CI`。组织主分支要求该检查和 `PR Agent - Review` 同时通过。仍需由未参与实现的 Codex 独立审查最新差异，解决阻断意见，确认最新提交和合并候选。

在源码仓库根目录使用独立的 Python 3.12 环境、Git 2.28 或更新版本，以及 Node.js 22.12 或更新版本。控制台日常运行无需 Node.js。

```sh
python3 -m pip install -r skills/skill-release-check/scripts/requirements.txt -r console/requirements.txt
python3 -m pip check
python3 -I -B tools/check_project.py
```

检查会核对技能入口、界面、文档和索引，运行项目、控制台、制品传输和前端回归测试。Git 传输测试使用临时仓库，发布测试模拟远端响应。PR 最后会从合并候选试打包、验证 ZIP 和 SHA256SUMS，不上传发布附件。

本地试打包可运行 `python3 -I tools/package_release.py HEAD /path/to/empty-output`。脚本从指定提交读取版本和文件，ZIP 内包含控制台、技能、许可证以及标明提交、文件摘要和权限的 RELEASE.json。GitHub 自动生成的源码归档不包含这份发行清单。

## 主分支与发布自动化

- 组织统一镜像服务按五分钟间隔请求调度，按需创建或复用个人镜像 PR。审查无阻断且满足分支保护后，服务将个人 `main` 快进到组织 `main`。遇到调度延迟时，可按[定时同步验收步骤](.github/DELIVERY.md#判断定时同步是否成功)核对。请勿向项目仓库上传私钥。
- 组织 `main` 更新触发 `Sync main and releases`，只读核验两端状态，最多等待 20 分钟。手动重跑时留空版本只核验主分支，填写版本则同时核验该版本的标签、发布信息和附件。
- 组织镜像服务会核对已发布版本，将原始标签、Release 和附件同步到个人仓库。发版前先确认版本镜像可用，通过 PR 更新版本和变更说明。在组织 `main` 手动运行 `Release` 时填写版本、完整提交 SHA、标题和说明。支持 `vX.Y.Z` 和 `vX.Y.Z-beta.N`。工作流只构建一次，核验草稿附件后在组织端发布，再显式调用只读镜像核验。
- 工作流变更复核、故障补跑和回退步骤见源码仓库的 `.github/DELIVERY.md`。镜像核验失败时保留已发布的组织版本。

## 使用范围

技能提供工作步骤和判定依据。安装包包含文档、界面配置和随技能提供的脚本。执行测试、操作 Docker 或发布版本时，仍需目标项目的工具、环境和对应授权。

例如，想确认一笔订单是否只通知一次，可以让 `$project-review` 检查重复请求经过哪些写入和队列，再让 `$project-acceptance` 在测试环境对照订单号核对实际送达次数。只有本地队列记录时，应保留接收端尚未验证的说明。

## 许可证

本仓库采用 [MIT 许可证](LICENSE)。
