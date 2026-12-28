"""从指定的 Git 提交打包 28 个技能、控制台和 Mac 启动器，不读取未跟踪文件。"""

import argparse
import hashlib
import json
import re
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LAUNCHER = "启动技能控制台.command"
ROOT_FILES = ("README.md", "LICENSE", LAUNCHER, "console/README.md",
              "console/LICENSE-lucide.txt", "console/requirements.txt",
              "console/server.py", "console/launch.py", "console/static/index.html", "console/static/app.js")


def git(*args):
    return subprocess.check_output(["git", "-C", str(REPO), *args])


def release_entries(sha):
    """从锁定提交读取发行路径及其 Git 模式和对象，不依赖制品附带的清单。"""
    entries = {}
    for record in git("ls-tree", "-r", "-z", sha).split(b"\0"):
        if not record:
            continue
        metadata, path = record.decode().split("\t", 1)
        if (path not in ROOT_FILES and not path.startswith("skills/")
                and not re.fullmatch(r"console/[a-z_]+\.py|console/static/[a-z_-]+\.(js|css|html|svg)", path)):
            continue
        mode, kind, oid = metadata.split()
        if kind != "blob" or mode not in ("100644", "100755"):
            raise ValueError(f"发行路径不是普通文件 {path}")
        entries[path] = (mode == "100755", oid)
    if not set(ROOT_FILES).issubset(entries):
        raise ValueError("提交缺少必需的发行文件")
    if not entries[LAUNCHER][0]:
        raise ValueError("启动器缺少可执行权限")
    return entries


def verify_payload(package, prefix, entries):
    """在打包和发布前分别核对 ZIP 与提交。发布任务不重新构建。"""
    paths = [m.filename for m in package.infolist() if not m.is_dir()]
    expected = {prefix + path for path in (*entries, "RELEASE.json")}
    if len(paths) != len(expected) or set(paths) != expected:
        raise ValueError("ZIP 发行文件列表与提交不符")
    for path, (executable, oid) in entries.items():
        member = package.getinfo(prefix + path)
        mode = member.external_attr >> 16
        if stat.S_IFMT(mode) not in (0, stat.S_IFREG) or bool(mode & stat.S_IXUSR) != executable:
            raise ValueError(f"ZIP 文件类型或执行权限不符 {path}")
        # 按 Git blob 的对象格式验证内容，覆盖控制台、启动器和所有技能文件。
        data = package.read(member)
        header = f"blob {len(data)}\0".encode("ascii")
        if hashlib.sha1(header + data, usedforsecurity=False).hexdigest() != oid:
            raise ValueError(f"ZIP 文件内容与提交不符 {path}")


def build(ref: str, output: Path) -> Path:
    sha = git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
    readme = git("show", sha + ":README.md").decode()
    match = re.search(r"^`(v[0-9]+\.[0-9]+\.[0-9]+(?:-beta\.[1-9][0-9]*)?)` 收录了 (\d+) 个", readme, re.M)
    if not match:
        raise ValueError("无法从 README 核实版本和技能数量")
    version, count = match.groups()
    prefix = f"skills-{version}/"
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"skills-{version}.zip"
    checksums = output / "SHA256SUMS"
    if target.exists() or checksums.exists():
        raise FileExistsError("请使用新的输出目录，保留已有制品。")

    entries = release_entries(sha)
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        archive = Path(tmp) / target.name
        git("archive", "--format=zip", "--prefix=" + prefix, "-o", str(archive),
            sha, "--", *entries)
        with zipfile.ZipFile(archive, "a") as package:
            files = {}
            modes = {}
            for member in package.infolist():
                if member.is_dir():
                    continue
                path = member.filename.removeprefix(prefix)
                if not member.filename.startswith(prefix) or stat.S_ISLNK(member.external_attr >> 16):
                    raise ValueError("发行包包含异常路径或符号链接")
                if path.startswith("skills/"):
                    files[path] = hashlib.sha256(package.read(member)).hexdigest()
                    modes[path] = 0o755 if (member.external_attr >> 16) & stat.S_IXUSR else 0o644
            if len([p for p in files if p.endswith("/SKILL.md")]) != int(count):
                raise ValueError("技能数量与 README 不一致")
            launcher = package.getinfo(prefix + LAUNCHER)
            data = {"version": version, "commit": sha, "files": files, "modes": modes}
            info = zipfile.ZipInfo(prefix + "RELEASE.json", date_time=launcher.date_time)
            info.external_attr = 0o100644 << 16
            package.writestr(info, json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
        with zipfile.ZipFile(archive) as package:
            if package.comment != sha.encode() or package.testzip() is not None:
                raise ValueError("ZIP 校验未通过")
            verify_payload(package, prefix, entries)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        archive.rename(target)
        checksums.write_text(f"{digest}  {target.name}\n", encoding="ascii")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ref", help="已经核实的提交或标签")
    parser.add_argument("output", type=Path, help="独立输出目录")
    args = parser.parse_args()
    print(build(args.ref, args.output))
