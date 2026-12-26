# Codex 本地技能控制台

在浏览器里管理当前用户的技能目录。程序默认读取 `~/.codex/skills/`，设置过 `CODEX_HOME` 时读取其 `skills/` 子目录。系统技能、插件、项目级技能和隐藏目录不在管理范围内。

## 在这台 Mac 上打开

双击仓库根目录的 [启动技能控制台.command](../启动技能控制台.command)，或在项目根目录运行以下命令。

```sh
./启动技能控制台.command
```

打开 [本地控制台](http://127.0.0.1:8428/)。重复打开会复用已有实例。启动器在已安装 LocalPortManager 的 Mac 上核对项目目录与端口登记，使用本地独立进程，不安装开机任务或自动保活。关闭浏览器标签页后本地服务继续运行。需要停止时，在终端运行 `lsof -nP -iTCP:8428 -sTCP:LISTEN`，通过 `ps -p <PID> -o command=` 核实是本仓库的 `console/server.py`，再在活动监视器中退出对应进程。不要停止未知服务。

## 使用

- **技能库**　按名称、标识和描述搜索，按来源、类别及状态筛选。按 ⌘ K 或 Ctrl K 聚焦搜索。收藏、视图和排序保存在当前浏览器中。
- **开关**　列表默认按本地 Codex 用户配置显示。点右上角刷新可向本机 Codex CLI 请求重新扫描。切换时调用本地 App Server 的 `skills/config/write` 并回读。新建会话可验证变更，已有会话可能仍保留先前的上下文。
- **新建与编辑**　新建会写入独立技能目录、`SKILL.md` 和 `agents/openai.yaml`。编辑仅修改正文，保留文件头及附属文件。手动更新文件后，请刷新再继续编辑。
- **版本对比**　启动时使用本地 Git 的最新正式版本标签作为基准，不访问 GitHub。按技能目录中的文件路径与内容判定是否一致。没有本地发行标签时只能与有效的历史备份比较。拉取新标签后需重启服务更新基准。
- **备份与恢复**　可备份全部或选定的技能。备份写入 `$CODEX_HOME/backups/skills-console-*/`，包含完整文件与 SHA-256 清单。支持校验通过的 `skills-before-*/original/` 旧备份。恢复前显示目标版本将增加、删除和修改的内容。编辑和恢复都会先备份当前技能，发现版本变化则停止。恢复只针对已安装技能，按目录替换，未备份的新增文件也会从当前目录移出。备份不包含开关设置和收藏。
- **数据边界**　服务仅绑定本机回环地址，拒绝跨源 API 请求。技能正文和差异可能含本机私有内容，勿将控制台反向代理到外网或分享给不受信任的用户。同一台电脑上的其他进程也可能访问本地服务。请仅恢复可信版本。不会运行技能附带的脚本。

## 手动启动与测试

需要 Python 3.12 或更新版本、PyYAML 和 Git。技能开关及主动刷新需要本机安装支持相应接口的 Codex CLI。界面使用仓库中的本地图标和绘图代码，无需前端构建或在线 CDN。

```sh
python3.12 -m venv console/.venv
console/.venv/bin/python -m pip install -r console/requirements.txt
console/.venv/bin/python console/server.py --port 8428 --open
```

前台启动可用 Ctrl C 停止。请先确认对应端口空闲且属于本项目。不要同时运行两个实例。运行隔离测试可用以下命令。

```sh
console/.venv/bin/python -m unittest discover -s console/tests -v
```

图标来自 Lucide v0.468.0，许可见 [LICENSE-lucide.txt](LICENSE-lucide.txt)。
