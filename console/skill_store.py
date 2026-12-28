"""读取本地技能和发行目录，保存可校验、可逐项恢复的目录快照。"""

import ctypes
import difflib
import errno
import hashlib
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from functools import wraps
from pathlib import Path

import yaml

if __package__:
    from .skill_metadata import load_frontmatter
else:
    from skill_metadata import load_frontmatter


FILE_LIMIT = 16 * 1024 * 1024
SKILL_LIMIT = 64 * 1024 * 1024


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


def _exchange_paths(fd, name, slot):
    """一次系统调用交换两个已存在的文件或目录，进程中断也不会留下缺失的入口。"""
    unsupported = "当前系统或文件系统不支持原子交换，无法保存或恢复技能。"
    symbol = {"darwin": "renameatx_np", "linux": "renameat2"}.get(sys.platform)
    swap = getattr(ctypes.CDLL(None, use_errno=True), symbol, None) if symbol else None
    if swap is None:
        raise SkillError(unsupported)
    swap.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    swap.restype = ctypes.c_int
    # Darwin 的 RENAME_SWAP 与 Linux 的 RENAME_EXCHANGE 均为 0x02。
    if swap(fd, os.fsencode(name), fd, os.fsencode(slot), 0x02) != 0:
        error = ctypes.get_errno()
        if error in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EXDEV):
            raise SkillError(unsupported)
        raise OSError(error, os.strerror(error))


def _remove_staging(folder, expected):
    if not os.path.samestat(folder.lstat(), expected):
        raise SkillError(f"暂存目录已被替换，已保留 skills/{folder.name}，请人工核对。")
    # 仅放开即将删除的目录的所有者写权限，包含只读子目录。不要跟随链接。
    for _, _, _, fd in os.fwalk(folder, follow_symlinks=False):
        mode = os.fstat(fd).st_mode
        if not mode & stat.S_IWUSR:
            os.fchmod(fd, mode | stat.S_IWUSR)
    shutil.rmtree(folder)


def _rollback_restore(fd, local, slot, staged, previous, expected_revision):
    # 新目录校验失败时可能还未读过旧目录。回滚前核对其完整内容及两边目录身份。
    try:
        if (_snapshot(slot).revision == expected_revision
                and os.path.samestat(local.lstat(), staged)
                and os.path.samestat(slot.lstat(), previous)):
            _exchange_paths(fd, local.name, slot.name)
            if os.path.samestat(local.lstat(), previous) and os.path.samestat(slot.lstat(), staged):
                return
    except (OSError, SkillError):
        pass
    raise SkillError(f"恢复回滚未完成，请人工核对当前目录、保留的 skills/{slot.name} 和自动备份。") from None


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
        final = os.fstat(f.fileno())
        if (len(data) != info.st_size or final.st_mtime_ns != info.st_mtime_ns
                or final.st_mode != info.st_mode):
            raise SkillError("读取时文件发生变化，请刷新后重试。")
        return data, info


@dataclass
class _Tree:
    data: dict
    # 文件按相对路径索引，目录以 / 结尾。./ 记录技能根目录的权限。
    modes: dict
    modified: float

    @property
    def revision(self):
        h = hashlib.sha256()
        for path, mode in sorted(self.modes.items()):
            h.update(path.encode() + b'\0' + mode.to_bytes(2))
            if path in self.data:
                h.update(hashlib.sha256(self.data[path]).digest())
        return h.hexdigest()

    def check_replacement(self, path, content):
        total = sum(map(len, self.data.values())) - len(self.data[path]) + len(content)
        if len(content) > FILE_LIMIT or total > SKILL_LIMIT:
            raise SkillError("保存后单个文件将超过 16 MiB 或技能目录将超过 64 MiB。")

    def write_into(self, folder):
        directories = sorted(p for p in self.modes if p.endswith('/'))
        for path in directories:
            if path != './':
                (folder / path).mkdir(mode=0o700)
        for path, data in self.data.items():
            dst = folder / path
            with dst.open('xb') as f:
                os.fchmod(f.fileno(), self.modes[path])
                f.write(data)
        # 子项写完后再还原目录权限，兼容只读目录和空目录。
        for path in reversed(directories):
            (folder / path).chmod(self.modes[path])


def _snapshot(folder):
    files, modes = {}, {}
    folder = _directory(folder)
    modified, remaining = folder.stat().st_mtime, SKILL_LIMIT

    def fail(error):
        raise error

    for base, dirs, names, fd in os.fwalk(folder, follow_symlinks=False, onerror=fail):
        relative = Path(base).relative_to(folder)
        modes[relative.as_posix() + '/'] = os.fstat(fd).st_mode & 0o777
        directory_names = set(dirs)
        for name in dirs + names:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if any(c in name for c in "\r\n\\") or not (
                stat.S_ISDIR(info.st_mode) if name in directory_names else stat.S_ISREG(info.st_mode)
            ):
                raise SkillError("技能包含链接、特殊文件或无效文件名，已停止操作。")
        for name in names:
            key = (relative / name).as_posix()
            data, info = _read(fd, name, min(remaining, FILE_LIMIT))
            files[key], modes[key] = data, info.st_mode & 0o777
            remaining -= len(data)
            modified = max(info.st_mtime, modified)
    if 'SKILL.md' not in files:
        raise SkillError("目录缺少 SKILL.md。")
    return _Tree(files, modes, modified)


def _metadata(skill, tree):
    issues = []

    def mapping(raw, label, loader=yaml.safe_load):
        try:
            value = loader(raw)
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
    meta = mapping(match[1] if match else '', "SKILL.md 文件头", load_frontmatter)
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
        'summary': string(ui.get('short_description')),
        'prompt': string(ui.get('default_prompt')),
        'body': body,
        'files': sorted(tree.data),
        'updated': int(tree.modified),
        'revision': tree.revision,
        'issues': issues,
    }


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


def _tree_checks(trees):
    # 保留既有逐文件 SHA256SUMS，另外校验目录结构和权限。
    return ''.join(f'{tree.revision}  {name}\n' for name, tree in sorted(trees.items())).encode()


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
        info = _metadata(skill, tree)
        info['source'] = 'custom'
        if self.release.exists():
            ref = _directory(self.release) / skill
            if os.path.lexists(ref):
                try:
                    info['source'] = 'release' if tree.revision == _snapshot(ref).revision else 'modified'
                except (OSError, SkillError):
                    info['issues'].append("无法核对发行版")
        return info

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
                info = self._info(folder.name)
                del info['body']
                info['files'] = len(info['files'])
            except (SkillError, OSError):
                info = dict(id=folder.name, title=folder.name, files=0, source='custom', revision='',
                            updated=0, description='', summary='', prompt='', issues=['无法安全读取技能目录'])
            rows.append(info)
        return rows

    @_safe_io
    def detail(self, id):
        return self._info(id)

    def _open_backup(self, backup_id):
        match = re.fullmatch(r'skills-(?:before-|console-(manual|auto)-).+', _name(backup_id))
        if not match:
            raise SkillError("找不到指定的技能备份。")
        folder = _directory(_directory(self._backups) / backup_id)
        originals = _directory(folder / 'original')
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            raw, info = _read(fd, 'SHA256SUMS', 4 * 1024 * 1024)
            expected = None
            if backup_id.startswith(f'skills-console-{match[1]}-v2-'):
                expected, _ = _read(fd, 'TREE-SHA256SUMS', 4 * 1024 * 1024)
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
        if not trees or hashes != _manifest(trees) or (expected is not None and expected != _tree_checks(trees)):
            raise SkillError("备份校验失败，已停止恢复。")
        return dict(id=backup_id, created=int(info.st_mtime), kind=match[1] or 'existing', skills=list(trees)), trees

    @_safe_io
    def backups(self):
        if not os.path.lexists(self._backups):
            return []
        rows = []
        for folder in _directory(self._backups).iterdir():
            try:
                row = self._open_backup(folder.name)[0]
            except (SkillError, OSError):
                continue
            # 旧句柄仍可写入原件。仅展示位置，不将它混入校验过的恢复源。
            if row['kind'] == 'auto':
                old_dir = self._local / f'.skill-restore-{folder.name}'
                old_file = self._local / f'.editing-{folder.name}' / 'previous'
                try:
                    if old_dir.is_dir() and not old_dir.is_symlink():
                        row['retained'] = f'skills/{old_dir.name}'
                    elif not old_file.parent.is_symlink() and old_file.is_file() and not old_file.is_symlink():
                        row['retained'] = f'skills/{old_file.parent.name}/previous'
                except OSError:
                    pass  # 原件被移动或不可读时，自动备份仍然可用。
            rows.append(row)
        return sorted(rows, key=lambda x: (x['created'], x['id']), reverse=True)

    def _save(self, trees, kind):
        root = self._backups
        root.mkdir(mode=0o700, exist_ok=True)
        _directory(root)
        backup_id = f"skills-console-{kind}-v2-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(5)}"
        target = root / backup_id
        with tempfile.TemporaryDirectory(dir=root, prefix='.saving-') as tmp:
            folder = Path(tmp)
            (folder / 'original').mkdir(mode=0o700)
            for name, tree in trees.items():
                destination = folder / 'original' / name
                destination.mkdir(mode=0o700)
                tree.write_into(destination)
            checks = sorted(_manifest(trees).items())
            (folder / 'SHA256SUMS').write_text(''.join(f'{digest}  {path}\n' for path, digest in checks))
            (folder / 'TREE-SHA256SUMS').write_bytes(_tree_checks(trees))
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
        for path in sorted(here.modes.keys() | there.modes.keys()):
            before, after = here.modes.get(path), there.modes.get(path)
            notes = []
            if before != after:
                kind = '目录权限' if path.endswith('/') else '文件权限'
                left = '无' if before is None else f'{before:04o}'
                right = '无' if after is None else f'{after:04o}'
                notes.append(f'{kind} {left} → {right}')
            if here.data.get(path) != there.data.get(path):
                notes.append(_diff(path, here.data.get(path, b''), there.data.get(path, b'')))
            if not notes:
                continue
            status = 'added' if before is None else 'removed' if after is None else 'changed'
            changes.append(dict(path=path, status=status, diff='\n'.join(notes)))
        return dict(id=id, revision=here.revision, sourceRevision=there.revision, files=changes)

    @_safe_io
    def restore(self, id, source, revision, source_revision):
        local = self._local / _name(id)
        previous = local.lstat()
        current = _snapshot(local)
        target = self._source(id, source)
        if current.revision != revision or target.revision != source_revision:
            raise SkillError("本地技能或目标版本已经变化，请重新对比。")
        if revision == source_revision:
            raise SkillError("内容相同，无需恢复。")
        backup = self._save({id: current}, 'auto')
        # 同一父目录内交换，Linux 上只读根目录也无需改写 ..。
        slot = local.parent / f".skill-restore-{backup['id']}"
        slot.mkdir(mode=0o700)
        staged = slot.lstat()
        exchanged = False
        try:
            target.write_into(slot)
            if (_snapshot(slot).revision != source_revision
                    or _snapshot(local).revision != revision
                    or self._source(id, source).revision != source_revision
                    or not os.path.samestat(local.lstat(), previous)
                    or not os.path.samestat(slot.lstat(), staged)):
                raise SkillError("文件在恢复期间发生变化，请重新对比。")
            fd = os.open(local.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                _exchange_paths(fd, id, slot.name)
                exchanged = True
                try:
                    if _snapshot(local).revision != source_revision:
                        raise SkillError("恢复后校验失败。")
                    # 已打开的旧文件即使移走了目录也能被写入，交换后再核验一次。
                    if (_snapshot(slot).revision != revision
                            or not os.path.samestat(slot.lstat(), previous)):
                        raise SkillError("恢复期间旧目录仍有写入或被替换，请重新对比。")
                    if not os.path.samestat(local.lstat(), staged):
                        raise SkillError("安装目录已被替换。")
                except Exception:
                    _rollback_restore(fd, local, slot, staged, previous, revision)
                    raise
            finally:
                os.close(fd)
        finally:
            # 仅清理从未安装的暂存目录。成功交换后旧句柄仍可能写入原件，
            # 不修改其权限或删除它，也不因事后清理失败而误报恢复失败。
            if not exchanged:
                _remove_staging(slot, staged)
        return {'id': id, 'backup': backup['id'], 'retained': f'skills/{slot.name}'}
