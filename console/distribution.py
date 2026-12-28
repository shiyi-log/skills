"""对 Git 仓库或正式 ZIP 创建一次性、已核验的版本对比基准。"""

import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path

STABLE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
VERSION = re.compile(STABLE.pattern + r"(?:-beta\.[1-9][0-9]*)?")


def _bundle(repo, dest):
    manifest = repo / "RELEASE.json"
    if manifest.is_symlink() or manifest.stat().st_size > 1024 * 1024:
        raise ValueError("无效的发行清单")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or not VERSION.fullmatch(str(data.get("version", "")))
            or not re.fullmatch(r"[0-9a-f]{40}", str(data.get("commit", "")))):
        raise ValueError("无效的版本或提交")
    files = data.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("缺少技能校验清单")
    # 旧版清单只记录内容。新包从 Git 的执行位生成权限，不继承解压工具的默认值。
    modes = data.get("modes")
    if "modes" not in data and data["version"] in ("v0.5.0", "v0.5.1"):
        modes = dict.fromkeys(files, 0o644)
    if (not isinstance(modes, dict) or modes.keys() != files.keys()
            or any(type(mode) is not int or mode not in (0o644, 0o755) for mode in modes.values())):
        raise ValueError("无效的发行文件权限")
    # 只复制清单内的普通文件，避免把解压后本机新增的文件带入恢复源。
    for name, digest in files.items():
        parts = name.split("/")
        if (len(parts) < 3 or parts[0] != "skills" or "\\" in name
                or any(not s or s in (".", "..") for s in parts)
                or f"skills/{parts[1]}/SKILL.md" not in files):
            raise ValueError("无效的技能路径")
        source = repo / name
        if source.resolve(strict=True) != source or not source.is_file():
            raise ValueError("发行文件类型异常")
        content = source.read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("发行文件已变更")
        target = dest / name
        target.parent.mkdir(exist_ok=True, parents=True)
        with target.open("xb") as f:
            os.fchmod(f.fileno(), modes[name])
            f.write(content)
    return data["version"]


def _git(repo, dest):
    # ZIP 可能正好解压在另一个仓库内，不向父目录寻找标签。
    if not (repo / ".git").exists():
        raise ValueError("没有本仓库的 Git 元数据")

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], timeout=30, stderr=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )

    if Path(os.fsdecode(git("rev-parse", "--show-toplevel")).rstrip("\n")).resolve() != repo:
        raise ValueError("仓库根目录不符")
    tags = git("tag", "--list", "v*", "--sort=-v:refname").decode().splitlines()
    tag = next(t for t in tags if STABLE.fullmatch(t))
    export = git("-c", "tar.umask=0022", "archive", "--format=tar", f"refs/tags/{tag}", "--", "skills")
    with tarfile.open(fileobj=io.BytesIO(export)) as archive:
        if any(not (m.isfile() or m.isdir()) for m in archive):
            raise ValueError("异常的发行目录")
        archive.extractall(dest, filter="data")
    return tag


@contextmanager
def baseline(repo: Path):
    repo = repo.resolve()
    with tempfile.TemporaryDirectory(prefix="skills-release-") as folder:
        dest = Path(folder)
        try:
            loader = _bundle if os.path.lexists(repo / "RELEASE.json") else _git
            tag = loader(repo, dest)
            location = dest / "skills"
            # Git 发行目录统一为 0755。ZIP 复制和 tar 解压都会受进程 umask
            # 影响，显式核定各层目录，避免同一版本生成不同的权限差异。
            for directory, _, _ in os.walk(location):
                os.chmod(directory, 0o755)
        except (OSError, subprocess.SubprocessError, StopIteration, tarfile.TarError, ValueError, RuntimeError):
            # 校验失败时不回退到工作区，避免恢复来源混淆。
            location, tag = dest / "unavailable", ""
        yield location, tag
