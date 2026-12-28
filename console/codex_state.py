"""Codex 用户技能开关。只从本地配置读取，只通过官方 App Server 写入。"""

import asyncio
import json
import os
import re
import stat
import tomllib
from pathlib import Path

import yaml

if __package__:
    from .skill_metadata import load_frontmatter
    from .skill_store import FILE_LIMIT, SkillError, _read
else:
    from skill_metadata import load_frontmatter
    from skill_store import FILE_LIMIT, SkillError, _read


class StateError(Exception):
    """可直接显示的状态提示，不包含配置原文或进程日志。"""


_NAME = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,159}")
_HEADER = re.compile(rb"\A(?:\xef\xbb\xbf)?---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.S)


def _entry_name(path):
    """名称规则匹配文件头，名称缺省时与 CLI 一样使用技能目录名。"""
    try:
        # 与技能详情共用单文件读取上限。256 KiB 仅约束编辑时提交的正文。
        content, _ = _read(None, path, FILE_LIMIT)
        header = _HEADER.match(content)
        if not header:
            return None
        name = load_frontmatter(header[1]).get("name")
        if name is None:
            return path.parent.name
        return (name.strip() or path.parent.name) if isinstance(name, str) else None
    except (SkillError, OSError, ValueError, yaml.YAMLError, RecursionError):
        return None


def _file_key(path):
    # 路径的大小写在不同文件系统上规则不同，按实际文件匹配。
    try:
        info = path.stat()
        return info.st_dev, info.st_ino
    except OSError:
        return None


class CodexState:
    def __init__(self, home: Path):
        home = Path(home).absolute()
        if home.is_symlink():
            raise StateError("Codex 主目录是符号链接，无法管理技能开关。")
        self.home = home.resolve()
        self.skills = self.home / "skills"
        self.config = self.home / "config.toml"

    def _entries(self) -> dict[str, Path]:
        try:
            if self.home.is_symlink() or self.skills.is_symlink():
                raise StateError("无法通过符号链接管理技能。")
            if not self.skills.exists():
                return {}
            entries = {}
            for folder in self.skills.iterdir():
                if not _NAME.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
                    continue
                entry = folder / "SKILL.md"
                if entry.is_file() and not entry.is_symlink() and entry.stat().st_nlink == 1:
                    entries[folder.name] = entry
            return entries
        except OSError:
            raise StateError("无法读取本地技能目录，请检查访问权限。") from None

    def _settings(self):
        try:
            try:
                info = self.config.lstat()
            except FileNotFoundError:
                return {}, {}
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise StateError("配置文件是链接或特殊文件，拒绝修改。")
            with self.config.open("rb") as source:
                configs = tomllib.load(source).get("skills", {}).get("config", [])
            if not isinstance(configs, list):
                raise ValueError
            # CLI 按声明顺序应用规则。保留最后一条匹配的位置，包括显式启用。
            paths, names = {}, {}
            for index, item in enumerate(configs):
                if not isinstance(item, dict) or type(item.get("enabled")) is not bool:
                    raise ValueError
                rule = (index, item["enabled"])
                if "path" in item and "name" not in item:
                    # 与 App Server 一致，~ 指向用户 HOME，仅普通相对路径基于 CODEX_HOME。
                    configured = Path(item["path"]).expanduser()
                    path = configured if configured.is_absolute() else self.home / configured
                    key = _file_key(Path(os.path.normpath(path)))
                    if key is not None:
                        paths[key] = rule
                elif "name" in item and "path" not in item:
                    if not isinstance(item["name"], str):
                        raise ValueError
                    names[item["name"]] = rule
            return paths, names
        except (AttributeError, OSError, TypeError, ValueError, RuntimeError):
            raise StateError("无法解析 Codex 技能配置，请检查 config.toml。") from None

    def status(self, force=False) -> dict[str, bool]:
        entries = self._entries()
        paths, names = self._settings()
        if not entries:
            return {}
        if force:
            return self._run(entries)
        states = {}
        for key, path in entries.items():
            by_path = paths.get(_file_key(path), (-1, True)) if paths else (-1, True)
            by_name = names.get(_entry_name(path), (-1, True)) if names else (-1, True)
            states[key] = max(by_path, by_name)[1]
        return states

    def set_enabled(self, skill_id: str, enabled: bool) -> bool:
        if not isinstance(skill_id, str) or type(enabled) is not bool:
            raise StateError("请指定有效的技能和启用状态。")
        entries = self._entries()
        if skill_id not in entries:
            raise StateError("只能切换本地用户技能，请刷新列表。")
        self._settings()
        return self._run(entries, skill_id, enabled)[skill_id]

    def _run(self, entries, target=None, enabled=None):
        try:
            return asyncio.run(asyncio.wait_for(self._session(entries, target, enabled), 40))
        except FileNotFoundError:
            raise StateError("找不到 Codex CLI，请检查安装和启动环境。") from None
        except (TimeoutError, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            raise StateError("无法确认 Codex 的实际状态，请刷新后再操作。") from None

    async def _session(self, entries, target, enabled):
        proc = await asyncio.create_subprocess_exec(
            "codex", "app-server", "--listen", "stdio://", "--disable", "apps",
            "--disable", "plugins", "-c", "analytics.enabled=false",
            cwd=self.home, env={**os.environ, "CODEX_HOME": str(self.home)},
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=16 * 1024 * 1024,
        )

        async def call(method, params, req_id=None):
            message = {"jsonrpc": "2.0", "method": method, "params": params}
            if req_id is not None:
                message["id"] = req_id
            proc.stdin.write((json.dumps(message) + "\n").encode())
            await proc.stdin.drain()
            if req_id is None:
                return
            while line := await proc.stdout.readline():
                reply = json.loads(line)
                if reply.get("id") != req_id or "method" in reply:
                    continue
                if "error" in reply:
                    raise StateError("Codex 未能完成操作，请核对 CLI 版本和配置后刷新。")
                return reply["result"]
            raise StateError("Codex 连接已关闭，请刷新后再操作。")

        async def scan(req_id):
            result = await call("skills/list", {"cwds": [str(self.home)], "forceReload": True}, req_id)
            skills = result["data"][0]["skills"]
            by_path = {s["path"]: s for s in skills if s.get("scope") == "user"}
            found = {k: by_path[str(p)] for k, p in entries.items() if str(p) in by_path}
            if any(type(s.get("enabled")) is not bool for s in found.values()):
                raise StateError("无法确认 Codex 的实际状态，请刷新后再操作。")
            return found

        try:
            client = {"name": "skills_console", "version": "1.0"}
            init = await call("initialize", {"clientInfo": client}, 1)
            if Path(init["codexHome"]).resolve() != self.home:
                raise StateError("Codex 返回了不同的主目录，已停止操作。")
            await call("initialized", {})
            live = await scan(2)
            if target is not None:
                if target not in live or self._entries().get(target) != entries[target]:
                    raise StateError("Codex 未加载该技能，或文件已经变化，请刷新。")
                # 精确到用户技能入口，避免更改插件或其他同名技能。
                if live[target]["enabled"] is not enabled:
                    _, names = self._settings()
                    # CLI 启用时会删除路径项，无法还原覆盖名称禁用的显式启用例外。
                    # 即使写接口返回成功，重新扫描也会再次停用。不要破坏原有例外。
                    if not names.get(live[target]["name"], (-1, True))[1]:
                        if not enabled:
                            raise StateError("此技能由路径例外启用，停用后无法自动恢复例外。请先在 Codex 中核对名称规则。")
                        raise StateError("此技能被名称规则禁用，请先在 Codex 中核对该规则。")
                    params = {"path": str(entries[target]), "enabled": enabled}
                    result = await call("skills/config/write", params, 3)
                    live = await scan(4)
                    if (result["effectiveEnabled"] is not enabled
                            or live.get(target, {}).get("enabled") is not enabled):
                        raise StateError("Codex 的回读结果与请求不符，请刷新后检查配置。")
            return {name: s["enabled"] for name, s in live.items()}
        finally:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except TimeoutError:
                proc.kill()
                await proc.wait()
