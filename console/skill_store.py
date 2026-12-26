"""读取本地技能和发行目录，保存可校验、可逐项恢复的目录快照。"""

import difflib
import hashlib
import os
import re
import secrets
import shutil
import stat
import tempfile
import time
from dataclasses import dataclass
from functools import wraps
from pathlib import Path

import yaml


class SkillError(Exception):
    """可直接显示的错误，不包含本机路径或文件内容。"""


def _safe_io(method):
    @wraps(method)
    def checked(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except OSError:
            raise SkillError("无法读写技能目录，请确认目录仍存在、权限和磁盘空间正常。") from None
    return checked


def _name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,159}", value):
        raise SkillError("技能或备份名称无效。")
    return value


def _directory(path):
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise SkillError("目录异常，已拒绝访问链接或特殊文件。")
    return path


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read(parent, name, limit):
    # 先拒绝链接和特殊文件，再用同一文件描述符读取及核实类型。
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent), 'rb') as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise SkillError("技能包含链接或特殊文件，已停止操作。")
        if info.st_size > limit:
            raise SkillError("技能文件过大，请在本机手动检查。")
        data = f.read(info.st_size + 1)
        if len(data) != info.st_size or os.fstat(f.fileno()).st_mtime_ns != info.st_mtime_ns:
            raise SkillError("读取时文件发生变化，请刷新后重试。")
        return data, info


@dataclass
class _Tree:
    data: dict
    modes: dict
    modified: float

    @property
    def revision(self):
        h = hashlib.sha256()
        for path in sorted(self.data):
            h.update(path.encode() + b'\0' + hashlib.sha256(self.data[path]).digest())
        return h.hexdigest()

    def write(self, folder):
        folder.mkdir(mode=0o700)
        for path, data in self.data.items():
            dst = folder / path
            dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with dst.open('xb') as f:
                os.fchmod(f.fileno(), self.modes[path] & 0o777)
                f.write(data)


def _snapshot(folder):
    files, modes = {}, {}
    folder = _directory(folder)
    modified, remaining = folder.stat().st_mtime, 64 * 1024 * 1024

    def fail(error):
        raise error

    for base, dirs, names, fd in os.fwalk(folder, follow_symlinks=False, onerror=fail):
        directory_names = set(dirs)
        for name in dirs + names:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if any(c in name for c in "\r\n\\") or not (
                stat.S_ISDIR(info.st_mode) if name in directory_names else stat.S_ISREG(info.st_mode)
            ):
                raise SkillError("技能包含链接、特殊文件或无效文件名，已停止操作。")
        for name in names:
            key = (Path(base) / name).relative_to(folder).as_posix()
            data, info = _read(fd, name, min(remaining, 16 * 1024 * 1024))
            files[key], modes[key] = data, info.st_mode
            remaining -= len(data)
            modified = max(info.st_mtime, modified)
    if 'SKILL.md' not in files:
        raise SkillError("目录缺少 SKILL.md。")
    return _Tree(files, modes, modified)


def _metadata(skill, tree):
    issues = []

    def mapping(raw, label):
        try:
            value = yaml.safe_load(raw)
            if isinstance(value, dict):
                return value
        except (yaml.YAMLError, ValueError, RecursionError):
            pass
        issues.append(f"{label} 格式异常")
        return {}

    def string(value):
        return value.strip() if isinstance(value, str) else ''

    text = tree.data['SKILL.md'].decode('utf-8-sig', 'replace').replace('\r\n', '\n')
    match = re.match(r'\A---\n(.*?)\n---(?:\n|$)', text, re.S)
    meta = mapping(match[1] if match else '', "SKILL.md 文件头")
    # 保留 Markdown 代码块的缩进及行尾空格，与编辑入口的换行规范一致。
    body = (text[match.end():] if match else text).strip('\n')
    if meta.get('name') != skill:
        issues.append("技能名称与目录不一致")
    if not string(meta.get('description')):
        issues.append("缺少技能说明")
    ui = {}
    if 'agents/openai.yaml' in tree.data:
        ui = mapping(tree.data['agents/openai.yaml'], '界面配置').get('interface', {})
        if not isinstance(ui, dict):
            issues.append("界面字段异常")
            ui = {}
    heading = re.search(r'^#\s+(.+)$', body, re.M)
    return {
        'id': skill,
        'title': string(ui.get('display_name')) or (heading[1].strip() if heading else skill),
        'description': string(meta.get('description')),
        'prompt': string(ui.get('default_prompt')),
        'body': body,
        'files': sorted(tree.data),
        'updated': int(tree.modified),
        'revision': tree.revision,
        'issues': issues,
    }, string(ui.get('short_description'))


def _diff(path, left, right):
    if len(left) + len(right) > 256 * 1024 or b'\0' in left + right:
        return "二进制或大文件，仅显示文件变更状态。"
    try:
        a, b = left.decode().splitlines(), right.decode().splitlines()
    except UnicodeError:
        return "非 UTF-8 文件，仅显示文件变更状态。"
    if len(a) + len(b) > 6000:
        return "文件行数较多，仅显示文件变更状态。"
    lines = difflib.unified_diff(a, b, f'本地/{path}', f'目标/{path}', lineterm='')
    return '\n'.join(lines) or "文件内容为空或仅换行符发生变化。"


def _manifest(trees):
    return {f'{name}/{path}': _sha(data) for name, tree in trees.items() for path, data in tree.data.items()}


class SkillStore:
    def __init__(self, home: Path, release: Path):
        self.home = Path(home).absolute()
        self.release = Path(release).absolute()

    @property
    def _local(self):
        return _directory(_directory(self.home) / 'skills')

    @property
    def _backups(self):
        return _directory(self.home) / 'backups'

    def _info(self, skill):
        tree = _snapshot(self._local / _name(skill))
        info, brief = _metadata(skill, tree)
        info['source'] = 'custom'
        if self.release.exists():
            ref = _directory(self.release) / skill
            if os.path.lexists(ref):
                try:
                    info['source'] = 'release' if tree.revision == _snapshot(ref).revision else 'modified'
                except (OSError, SkillError):
                    info['issues'].append("无法核对发行版")
        return info, brief

    @_safe_io
    def list_skills(self):
        rows = []
        for folder in sorted(self._local.iterdir()):
            if folder.name.startswith('.') or folder.is_symlink() or not folder.is_dir():
                continue
            try:
                _name(folder.name)
            except SkillError:
                continue
            try:
                info, brief = self._info(folder.name)
                del info['body']
                info['description'] = brief or info['description']
                info['files'] = len(info['files'])
            except (SkillError, OSError):
                info = dict(id=folder.name, title=folder.name, files=0, source='custom', revision='',
                            updated=0, description='', prompt='', issues=['无法安全读取技能目录'])
            rows.append(info)
        return rows

    @_safe_io
    def detail(self, id):
        return self._info(id)[0]

    def _open_backup(self, backup_id):
        match = re.fullmatch(r'skills-(?:before-|console-(manual|auto)-).+', _name(backup_id))
        if not match:
            raise SkillError("找不到指定的技能备份。")
        folder = _directory(_directory(self._backups) / backup_id)
        originals = _directory(folder / 'original')
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            raw, info = _read(fd, 'SHA256SUMS', 4 * 1024 * 1024)
        finally:
            os.close(fd)
        # 清单仅用于比对，绝不把其中的路径当作读取或写入目标。
        hashes = {}
        for line in raw.decode('utf-8', 'replace').splitlines():
            checksum, sep, label = line.partition('  ')
            if not sep or label in hashes:
                raise SkillError("备份校验清单无效。")
            hashes[label] = checksum
        trees = {_name(p.name): _snapshot(p) for p in sorted(originals.iterdir())}
        if not trees or hashes != _manifest(trees):
            raise SkillError("备份校验失败，已停止恢复。")
        return dict(id=backup_id, created=int(info.st_mtime), kind=match[1] or 'existing', skills=list(trees)), trees

    @_safe_io
    def backups(self):
        if not os.path.lexists(self._backups):
            return []
        rows = []
        for folder in _directory(self._backups).iterdir():
            try:
                rows.append(self._open_backup(folder.name)[0])
            except (SkillError, OSError):
                continue
        return sorted(rows, key=lambda x: (x['created'], x['id']), reverse=True)

    def _save(self, trees, kind):
        root = self._backups
        root.mkdir(mode=0o700, exist_ok=True)
        _directory(root)
        backup_id = f"skills-console-{kind}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(5)}"
        target = root / backup_id
        with tempfile.TemporaryDirectory(dir=root, prefix='.saving-') as tmp:
            folder = Path(tmp)
            (folder / 'original').mkdir(mode=0o700)
            for name, tree in trees.items():
                tree.write(folder / 'original' / name)
            checks = sorted(_manifest(trees).items())
            (folder / 'SHA256SUMS').write_text(''.join(f'{digest}  {path}\n' for path, digest in checks))
            folder.rename(target)
        return self._open_backup(backup_id)[0]

    @_safe_io
    def backup(self, ids):
        if not isinstance(ids, list) or not ids:
            raise SkillError("请选择至少一个要备份的技能。")
        names = dict.fromkeys(_name(name) for name in ids)
        trees = {name: _snapshot(self._local / name) for name in names}
        return self._save(trees, 'manual')

    def _source(self, skill, source):
        if source == 'release':
            return _snapshot(_directory(self.release) / skill)
        tree = self._open_backup(source)[1].get(skill)
        if tree is None:
            raise SkillError("该份备份不包含所选技能。")
        return tree

    @_safe_io
    def compare(self, id, source='release'):
        here = _snapshot(self._local / _name(id))
        there = self._source(id, source)
        changes = []
        for path in sorted(here.data.keys() | there.data.keys()):
            if here.data.get(path) == there.data.get(path):
                continue
            status = 'added' if path not in here.data else 'removed' if path not in there.data else 'changed'
            changes.append(dict(path=path, status=status,
                                diff=_diff(path, here.data.get(path, b''), there.data.get(path, b''))))
        return dict(id=id, revision=here.revision, sourceRevision=there.revision, files=changes)

    @_safe_io
    def restore(self, id, source, revision, source_revision):
        local = self._local / _name(id)
        current = _snapshot(local)
        target = self._source(id, source)
        if current.revision != revision or target.revision != source_revision:
            raise SkillError("本地技能或目标版本已经变化，请重新对比。")
        if revision == source_revision:
            raise SkillError("内容相同，无需恢复。")
        backup = self._save({id: current}, 'auto')
        work = Path(tempfile.mkdtemp(dir=self.home, prefix='.skill-restore-'))
        old = work / 'previous'
        complete = False
        installed = False
        try:
            target.write(work / 'new')
            if (_snapshot(work / 'new').revision != source_revision
                    or _snapshot(local).revision != revision
                    or self._source(id, source).revision != source_revision):
                raise SkillError("文件在恢复期间发生变化，请重新对比。")
            local.rename(old)
            try:
                previous = _snapshot(old)
                if previous.revision != revision or previous.modes != current.modes:
                    raise SkillError("目录在恢复期间发生变化，请重新对比。")
                if os.path.lexists(local):
                    raise SkillError("安装位置出现新目录，已保留现场和自动备份。")
                (work / 'new').rename(local)
                installed = True
                if _snapshot(local).revision != source_revision:
                    raise SkillError("恢复后校验失败。")
                complete = True
            except Exception:
                if installed and os.path.lexists(local):
                    local.rename(work / 'interrupted')
                if not os.path.lexists(local):
                    old.rename(local)
                raise
        finally:
            # 回滚未完成或出现并发写入时保留现场及自动备份。
            if complete or not (os.path.lexists(old) or os.path.lexists(work / 'interrupted')):
                shutil.rmtree(work, ignore_errors=True)
        return {'id': id, 'backup': backup['id']}
