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
              "console/LICENSE-lucide.txt", "console/requirements.txt")


def git(*args):
    return subprocess.check_output(["git", "-C", str(REPO), *args])


def build(ref: str, output: Path) -> Path:
    sha = git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
    readme = git("show", sha + ":README.md").decode()
    match = re.search(r"^`(v[0-9]+\.[0-9]+\.[0-9]+)` 收录了 (\d+) 个", readme, re.M)
    if not match:
        raise ValueError("无法从 README 核实版本和技能数量")
    version, count = match.groups()
    prefix = f"skills-{version}/"
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"skills-{version}.zip"
    checksums = output / "SHA256SUMS"
    if target.exists() or checksums.exists():
        raise FileExistsError("请使用新的输出目录，保留已有制品。")

    # 只打包提交中的发行路径，避免包含本机虚拟环境、测试目录和生成文件。
    candidates = git("ls-tree", "-r", "--name-only", "-z", sha, "--", "console").decode().split("\0")
    runtime = [p for p in candidates if re.fullmatch(r"console/[a-z_]+\.py|console/static/[a-z_-]+\.(js|css|html|svg)", p)]
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        archive = Path(tmp) / target.name
        git("archive", "--format=zip", "--prefix=" + prefix, "-o", str(archive),
            sha, "--", *ROOT_FILES, "skills", *runtime)
        with zipfile.ZipFile(archive, "a") as package:
            files = {}
            for member in package.infolist():
                if member.is_dir():
                    continue
                path = member.filename.removeprefix(prefix)
                if not member.filename.startswith(prefix) or stat.S_ISLNK(member.external_attr >> 16):
                    raise ValueError("发行包包含异常路径或符号链接")
                if path.startswith("skills/"):
                    files[path] = hashlib.sha256(package.read(member)).hexdigest()
            if len([p for p in files if p.endswith("/SKILL.md")]) != int(count):
                raise ValueError("技能数量与 README 不一致")
            launcher = package.getinfo(prefix + LAUNCHER)
            if not (launcher.external_attr >> 16) & stat.S_IXUSR:
                raise ValueError("启动器缺少可执行权限")
            data = {"version": version, "commit": sha, "files": files}
            info = zipfile.ZipInfo(prefix + "RELEASE.json", date_time=launcher.date_time)
            info.external_attr = 0o100644 << 16
            package.writestr(info, json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
        with zipfile.ZipFile(archive) as package:
            if package.comment != sha.encode() or package.testzip() is not None:
                raise ValueError("ZIP 校验未通过")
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
