"""在用户技能目录新建技能或按版本编辑 Markdown 正文。"""

import os
import re
import tempfile
from pathlib import Path

import yaml

if __package__:
    from .skill_metadata import load_frontmatter
    from .skill_store import FILE_LIMIT, SkillError, _exchange_paths, _name, _read, _safe_io, _snapshot
else:
    from skill_metadata import load_frontmatter
    from skill_store import FILE_LIMIT, SkillError, _exchange_paths, _name, _read, _safe_io, _snapshot


_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
_HEADER = re.compile(rb"\A(?:\xef\xbb\xbf)?---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", re.S)
_CONFLICT = "技能已被修改，请重新载入后再编辑。"


def _line(value, label, limit):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or not value.isprintable():
        raise SkillError(f"{label}请填写 1 到 {limit} 个字符的单行文本。")
    return value.strip()


def _body(value):
    if not isinstance(value, str) or not value.strip():
        raise SkillError("请输入技能的 Markdown 正文。")
    text = value.replace("\r\n", "\n")
    if _CONTROL.search(text):
        raise SkillError("技能正文含无效字符。")
    if len(text.encode("utf-8")) > 256 * 1024:
        raise SkillError("技能正文不能超过 256 KiB。")
    return text.strip("\n")


def _yaml(data):
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=2048)


@_safe_io
def create_skill(store, skill_id: str, title: str, description: str, body: str) -> dict:
    if not isinstance(skill_id, str) or len(skill_id) > 64 or not _ID.fullmatch(skill_id):
        raise SkillError("技能标识限 1 到 64 个小写英文字母或数字，可用单个短横线分隔。")
    title = _line(title, "技能名称", 64)
    description = _line(description, "技能说明", 1024)
    if "<" in description or ">" in description or description.startswith("[TODO:"):
        raise SkillError("请移除说明中的尖括号或模板占位文本。")
    body = _body(body)
    target = store._local / skill_id
    if os.path.lexists(target):
        raise SkillError("技能标识已被占用，请换一个标识。")

    meta = _yaml({"name": skill_id, "description": description})
    interface = {
        "display_name": title,
        "short_description": description if len(description) <= 64 else description[:63] + "…",
        "default_prompt": f"请使用 ${skill_id} 协助我完成「{title}」任务。",
    }
    # 暂存目录与目标位于同一个文件系统。全部写好才公开，失败时不留半成品。
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".creating-") as tmp:
        stage = Path(tmp)
        (stage / "agents").mkdir(mode=0o700)
        (stage / "agents/openai.yaml").write_text(_yaml({"interface": interface}), encoding="utf-8")
        (stage / "SKILL.md").write_text(f"---\n{meta}---\n\n{body}\n", encoding="utf-8")
        if os.path.lexists(target):
            raise SkillError("技能标识已被占用，请刷新列表。")
        stage.rename(target)
    return {"id": skill_id}


def _exchange(fd, slot):
    _exchange_paths(fd, "SKILL.md", slot)


def _matches(actual, expected):
    return os.path.samestat(actual, expected) and (actual.st_mode & 0o777) == (expected.st_mode & 0o777)


def _verify_entry(folder, fd, expected, content):
    actual, entry = _read(fd, "SKILL.md", FILE_LIMIT)
    if (actual != content or not _matches(entry, expected)
            or not _matches((folder / "SKILL.md").lstat(), expected)
            or not os.path.samestat(folder.lstat(), os.fstat(fd))):
        raise SkillError(_CONFLICT)


def _verify_exchange(folder, fd, previous, original, staged, raw, content):
    try:
        displaced, old = _read(None, previous, FILE_LIMIT)
        _verify_entry(folder, fd, staged, content)
        replaced = not os.path.samestat(old, original)
        if replaced:
            # 检查后、交换前有其他编辑器替换了入口。仅在当前仍是刚写入的版本时交换回来。
            _exchange(fd, previous)
            _verify_entry(folder, fd, old, displaced)
            returned, info = _read(None, previous, FILE_LIMIT)
            if returned != content or not _matches(info, staged):
                raise SkillError(_CONFLICT)
        else:
            # 外部程序可能仍握有旧文件句柄。检测到延迟写入就保留双方内容。
            after = previous.lstat()
            if (displaced != raw or not _matches(old, original) or not _matches(after, old)
                    or after.st_size != old.st_size or after.st_ctime_ns != old.st_ctime_ns):
                raise SkillError(_CONFLICT)
    except (OSError, SkillError):
        (previous.parent / "proposed").write_bytes(content)
        raise SkillError(f"保存时目录、入口或权限已变化，已保留 skills/{previous.parent.name}/"
                         " 中的 previous 和 proposed，请人工核对。") from None
    if replaced:
        # 短暂作为入口的文件也可能被其他进程打开，回滚后仍保留该文件。
        raise SkillError(f"{_CONFLICT} 已保留 skills/{previous.parent.name}/previous。")


@_safe_io
def edit_skill(store, skill_id: str, revision: str, body: str) -> dict:
    body = _body(body)
    folder = store._local / _name(skill_id)
    tree = _snapshot(folder)
    if tree.revision != revision:
        raise SkillError(_CONFLICT)
    raw = tree.data["SKILL.md"]
    header = _HEADER.match(raw)
    if not header:
        raise SkillError("技能文件头不完整，请先在本机修复。")
    try:
        meta = load_frontmatter(header[1])
        original = raw[header.end():].decode("utf-8")
    except (UnicodeError, ValueError, yaml.YAMLError, RecursionError):
        raise SkillError("技能文件头或编码无效，请先在本机修复。") from None
    if not isinstance(meta, dict) or meta.get("name") != skill_id:
        raise SkillError("技能名与目录不符，请先在本机修复。")
    if body == original.replace("\r\n", "\n").strip("\n"):
        raise SkillError("正文没有变化，无需保存。")

    # 保留已有 YAML 的注释、引号、BOM 及换行格式，不重新序列化用户的元数据。
    newline = "\r\n" if b"\r\n" in header[0] else "\n"
    prefix = header[0] if header[0].endswith(b"\n") else header[0] + newline.encode()
    content = prefix + (newline + body.replace("\n", newline) + newline).encode()
    tree.check_replacement("SKILL.md", content)
    backup = store._save({skill_id: tree}, "auto")

    work = folder.parent / f".editing-{backup['id']}"
    work.mkdir(mode=0o700)
    previous = work / "previous"
    staged = None
    exchanged = False
    try:
        # 交换前是待保存的文件，交换后原入口留在同一路径，独立于校验过的备份。
        with previous.open("xb") as output:
            staged = os.fstat(output.fileno())
            os.fchmod(output.fileno(), tree.modes["SKILL.md"])
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
            staged = os.fstat(output.fileno())
        # 编辑期间外部工具可能更新目录。再次核对整个目录并绑定目标目录句柄。
        fd = os.open(folder, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if _snapshot(folder).revision != revision:
                raise SkillError(_CONFLICT)
            current, original = _read(fd, "SKILL.md", FILE_LIMIT)
            if (current != raw or (original.st_mode & 0o777) != tree.modes["SKILL.md"]
                    or not os.path.samestat(folder.lstat(), os.fstat(fd))):
                raise SkillError(_CONFLICT)
            _exchange(fd, previous)
            exchanged = True
            _verify_exchange(folder, fd, previous, original, staged, raw, content)
        finally:
            os.close(fd)
    finally:
        # 只清理尚未安装的本次暂存文件。系统调用返回前后发生异常时也不得删掉换出的原件。
        if (not exchanged and staged is not None and os.path.lexists(previous)
                and os.path.samestat(previous.lstat(), staged)):
            previous.unlink()
        if not os.path.lexists(previous):
            work.rmdir()
    return {"id": skill_id, "backup": backup["id"], "retained": f"skills/{work.name}/previous"}
