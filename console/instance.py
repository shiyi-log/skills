"""在本地启动器与控制台之间核对项目及用户目录。"""

import hashlib
import os
import stat
from pathlib import Path


def codex_home() -> Path:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().absolute()
    if home.is_symlink() or not home.is_dir():
        raise SystemExit("请确认 CODEX_HOME 指向已存在的目录，不能使用符号链接。")
    return home.resolve(strict=True)


def ensure_skills(home: Path):
    """首次使用时只在现有用户目录中创建 skills，不替换文件或链接。"""
    try:
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                os.mkdir("skills", mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
            if not stat.S_ISDIR(os.stat("skills", dir_fd=fd, follow_symlinks=False).st_mode):
                raise SystemExit("技能路径必须是实际目录，不能使用文件或符号链接。")
        finally:
            os.close(fd)
    except OSError:
        raise SystemExit("无法初始化用户技能目录，请检查 CODEX_HOME 和目录权限。") from None


def instance_id(project: Path, home: Path) -> str:
    # 仅用于防止误连其他控制台，不作为身份认证。响应头不直接返回目录名。
    scope = os.fsencode(project.resolve()) + b"\0" + os.fsencode(home.resolve())
    return hashlib.sha256(scope).hexdigest()
