"""可信 main 工作流的发布、补跑与镜像。只接受本项目固定的仓库对。"""

import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from time import monotonic, sleep
import zipfile

if __package__:
    from . import package_release
else:
    # Actions 以 python -I 运行脚本，仅从本提交的 tools 目录加载打包规则。
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import package_release

SOURCE = "shiyi-work/skills"
TARGET = "shiyi-log/skills"
IDS = {SOURCE: 1503371727, TARGET: 1495808016}
MAIN = "refs/heads/main"
VERSION = re.compile(r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-beta\.[1-9]\d*)?", re.ASCII)
SHA = re.compile(r"[a-f0-9]{40}")
FIELDS = ("tag_name", "name", "body", "prerelease")
NO_MANIFEST = {"v0.1.0", "v0.2.0", "v0.3.0", "v0.3.1", "v0.4.0"}
NO_MODES = {"v0.5.0", "v0.5.1"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*args, token="", data=None):
    env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "MIRROR_TOKEN")}
    if token:
        env["GH_TOKEN"] = token
    # gh 下载失败时可能把临时签名地址写入 stderr，避免它进入公开的 Actions 日志。
    stderr = subprocess.PIPE if args[0] == "gh" else None
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=stderr, check=True,
                          env=env, timeout=90).stdout


def git(*args):
    return run("git", *args).decode().strip()


def retry(operation):
    # 仅重试传输错误，每次写操作都由外层函数先回读远端，语义冲突直接失败。
    for attempt in range(3):
        try:
            return operation()
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if attempt == 2:
                raise
            sleep(2 ** attempt)


class Repository:
    def __init__(self, name, token):
        self.name = name
        self.url = f"https://github.com/{name}.git"
        self.token = token
        self.read_token = token or os.environ["GH_TOKEN"]
        info = self.api("")
        require(info["full_name"] == name and info["id"] == IDS[name]
                and info["visibility"] == "public" and not info["archived"]
                and info["default_branch"] == "main", f"{name} 身份、可见性或默认分支不符")
        if name == SOURCE:
            require(info.get("parent", {}).get("id") == IDS[TARGET], "Fork 关系已变化")

    def api(self, path, method="GET", body=None):
        endpoint = "repos/" + self.name + path
        if method == "GET":
            return json.loads(retry(lambda: run("gh", "api", endpoint, token=self.read_token)))
        self.writable()
        return json.loads(run("gh", "api", endpoint, "--method", method, "--input", "-",
                              token=self.token, data=json.dumps(body).encode()))

    def latest_version(self):
        # 首次正式发布前 GitHub 返回 404。只解析 --include 的 HTTP 状态行，
        # 不能把异常文本、响应正文里的数字或空响应当作「尚无正式版」。
        def response(raw):
            headers, separator, body = (raw or b"").replace(b"\r\n", b"\n").partition(b"\n\n")
            status = re.fullmatch(rb"HTTP/\d(?:\.\d)? ([0-9]{3})(?: .*)?", headers.split(b"\n", 1)[0])
            return (int(status[1]) if status and separator else None), body

        def query():
            try:
                raw = run("gh", "api", f"repos/{self.name}/releases/latest", "--include", token=self.read_token)
            except subprocess.CalledProcessError as error:
                code, _ = response(error.stdout)
                if code == 404:
                    return None
                if code is None or code == 429 or 500 <= code < 600:
                    raise
                raise ValueError(f"{self.name} 查询最新正式版失败（HTTP {code}）") from None
            code, body = response(raw)
            require(code == 200, "无法核实最新正式版的 HTTP 响应")
            try:
                row = json.loads(body)
            except ValueError:
                raise ValueError("最新正式版响应不是有效 JSON") from None
            tag = row.get("tag_name") if isinstance(row, dict) else None
            require(isinstance(tag, str) and VERSION.fullmatch(tag) and "-" not in tag
                    and row.get("draft") is False and row.get("prerelease") is False
                    and row.get("published_at"), "最新正式版响应无效")
            return tag

        try:
            return retry(query)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            # 读取已重试，阻止外层发布重试再次提交整套写操作。
            raise ValueError(f"{self.name} 查询最新正式版多次失败，停止发布") from None

    def writable(self):
        require(self.token, f"{self.name} 尚未配置专用镜像 App，请检查写入授权或由组织镜像服务补跑")

    def ref(self, name):
        data = retry(lambda: git("ls-remote", "--refs", self.url, name))
        if not data:
            return None
        oid, ref = data.split()
        require(ref == name and SHA.fullmatch(oid), "远端引用异常")
        return oid

    def fetch(self, name):
        retry(lambda: git("fetch", "--quiet", "--no-tags", self.url, name))
        return git("rev-parse", "FETCH_HEAD")

    def push(self, oid, ref):
        self.writable()
        # 不保存凭据，不跟随其他标签。普通推送拒绝非快进和已有标签冲突。
        run("git", "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential",
            "push", "--no-follow-tags", self.url, f"{oid}:{ref}", token=self.token)

    def release(self, version):
        pages = json.loads(retry(lambda: run("gh", "api", f"repos/{self.name}/releases?per_page=100",
                                             "--paginate", "--slurp", token=self.read_token)))
        matches = [row for page in pages for row in page if row["tag_name"] == version]
        require(len(matches) <= 1, f"{self.name} 存在同名发布或草稿")
        return matches[0] if matches else None

    def download(self, asset):
        import selectors

        name, size = asset["name"], asset["size"]
        check_asset_size(name, size)
        require(type(asset.get("id")) is int and asset["id"] > 0, "附件编号无效")
        args = ["gh", "api", f"repos/{self.name}/releases/assets/{asset['id']}",
                "-H", "Accept: application/octet-stream"]
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "MIRROR_TOKEN")}
        env["GH_TOKEN"] = self.read_token

        def transfer():
            # gh 负责认证及重定向。只读取声明体积加一个探测字节，避免
            # communicate 无界缓存，同时将整个请求限制在同一个超时窗口内。
            deadline = monotonic() + 90
            data = io.BytesIO()
            with subprocess.Popen(args, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, env=env) as process:
                try:
                    with selectors.DefaultSelector() as selector:
                        selector.register(process.stdout, selectors.EVENT_READ)
                        while True:
                            remaining = deadline - monotonic()
                            if remaining <= 0 or not selector.select(remaining):
                                raise subprocess.TimeoutExpired(args, 90)
                            chunk = os.read(process.stdout.fileno(), min(65536, size + 1 - data.tell()))
                            if not chunk:
                                break
                            data.write(chunk)
                            require(data.tell() <= size, f"{name} 下载超过声明大小")
                    code = process.wait(timeout=max(0, deadline - monotonic()))
                    if code:
                        raise subprocess.CalledProcessError(code, args)
                    require(data.tell() == size, f"{name} 下载大小不符")
                    return data.getvalue()
                finally:
                    if process.poll() is None:
                        process.kill()

        try:
            return retry(transfer)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            raise ValueError(f"{name} 多次下载失败，停止处理附件") from None

    def upload(self, version, file):
        self.writable()
        run("gh", "release", "upload", version, str(file), "--repo", self.name, token=self.token)


def ancestor(old, new):
    result = subprocess.run(["git", "merge-base", "--is-ancestor", old, new], check=False)
    require(result.returncode in (0, 1), "无法确定提交关系")
    return result.returncode == 0


def sync_main(source, target):
    # 整次同步至多发起三次推送。上游正常推进时，下一轮重新取数并核对快进关系。
    for attempt in range(3):
        head = source.fetch(MAIN)
        old = target.fetch(MAIN)
        if old != head:
            require(ancestor(old, head), "个人 main 领先或分叉，保留独有提交，停止同步")
            if source.ref(MAIN) != head:
                continue
            require(target.ref(MAIN) == old, "个人 main 在预检后发生变化")
            try:
                target.push(head, MAIN)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                # 服务端可能已经完成快进。先回读两端，避免因响应丢失而重复写入。
                observed = target.ref(MAIN)
                current = source.ref(MAIN)
                require(observed in (old, head), "个人 main 在推送期间发生变化，停止重试")
                if observed == old:
                    require(current == head, "推送结果未确认且组织 main 已更新，请在最新基线上补跑")
                    if attempt == 2:
                        raise
                    sleep(2 ** attempt)
                    continue
        require(target.ref(MAIN) == head, "个人 main 回读与预期不符")
        if source.ref(MAIN) == head:
            print(f"main 已对齐 {head}")
            return head
    raise ValueError("main 持续变化，需从最新基线补跑")


def tag_ref(version):
    require(VERSION.fullmatch(version), "版本须为 vX.Y.Z 或 vX.Y.Z-beta.N")
    return "refs/tags/" + version


def tag_commit(oid):
    return git("rev-parse", "--verify", oid + "^{commit}")


def ensure_tag(repo, ref, oid):
    def create():
        current = repo.ref(ref)
        if current is None:
            repo.push(oid, ref)
        require(repo.ref(ref) == oid, f"{repo.name} 的 {ref} 对象冲突或写入未确认")
    retry(create)


MAX_ZIP_BYTES = 64 * 1024 * 1024
MAX_CHECKSUM_BYTES = 4 * 1024
MAX_EXPANDED_BYTES = 256 * 1024 * 1024


def check_asset_size(name, size):
    limit = MAX_CHECKSUM_BYTES if name == "SHA256SUMS" else MAX_ZIP_BYTES
    require(type(size) is int and 0 < size <= limit, f"{name} 大小无效或超过上限")


def verify_files(version, commit, files, *, new_build=False):
    name = f"skills-{version}.zip"
    require(set(files) == {"SHA256SUMS", name}, "附件清单不一致")
    for filename, data in files.items():
        check_asset_size(filename, len(data))
    digest = hashlib.sha256(files[name]).hexdigest()
    require(files["SHA256SUMS"].decode("ascii").split() == [digest, name], "SHA256SUMS 校验失败")
    with zipfile.ZipFile(io.BytesIO(files[name])) as package:
        members = package.infolist()
        # testzip 也会展开文件，必须先检查整个目录中的声明体积。
        require(sum(member.file_size for member in members) <= MAX_EXPANDED_BYTES, "ZIP 展开总大小超过上限")
        require(package.comment == commit.encode() and package.testzip() is None, "ZIP 提交或完整性不符")
        prefix = f"skills-{version}/"
        require(len(members) == len(set(package.namelist())), "ZIP 有重复路径")
        hashes, modes = {}, {}
        for member in members:
            path = member.filename
            mode = member.external_attr >> 16
            require(path.startswith(prefix) and "\\" not in path
                    and all(s not in ("", ".", "..") for s in path.removesuffix("/").split("/"))
                    and not stat.S_ISLNK(mode), "ZIP 版本目录或路径不符")
            relative = path[len(prefix):]
            if relative.startswith("skills/") and not member.is_dir():
                hashes[relative] = hashlib.sha256(package.read(member)).hexdigest()
                modes[relative] = 0o755 if mode & stat.S_IXUSR else 0o644
        # 仅兼容已发布的历史格式。所有新构建都要提供内容和权限清单。
        manifest_name = prefix + "RELEASE.json"
        if new_build or version not in NO_MANIFEST or manifest_name in package.namelist():
            require(manifest_name in package.namelist(), "缺少发行清单 RELEASE.json")
            manifest = json.loads(package.read(manifest_name))
            require(isinstance(manifest, dict) and manifest.get("version") == version
                    and manifest.get("commit") == commit, "发行清单不符")
            require(hashes == manifest.get("files"), "技能文件与清单不一致")
            if new_build or version not in NO_MODES or "modes" in manifest:
                require(modes == manifest.get("modes") and all(type(m) is int for m in manifest["modes"].values()),
                        "技能文件权限与清单不一致")
        require(hashes and all(f"skills/{p.split('/')[1]}/SKILL.md" in hashes for p in hashes),
                "ZIP 缺少技能入口 SKILL.md")
        if new_build:
            package_release.verify_payload(package, prefix, package_release.release_entries(commit))
    print(f"{version} {commit} {name} SHA256 {digest}")


def read_build(folder, version):
    """先核对本次构建的完整附件清单和体积，再按各自的长度读取。"""
    expected = {"SHA256SUMS", f"skills-{version}.zip"}
    sizes = {}
    for path in folder.iterdir():
        require(path.name in expected, "构建附件清单不一致")
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode), "构建附件必须为普通文件")
        check_asset_size(path.name, info.st_size)
        sizes[path.name] = info.st_size
    require(sizes.keys() == expected, "构建附件清单不一致")
    files = {}
    for name, size in sizes.items():
        with (folder / name).open("rb") as source:
            files[name] = source.read(size + 1)
        require(len(files[name]) == size, f"{name} 读取时大小发生变化")
    return files


def read_assets(repo, release):
    assets = {}
    # 草稿可以只有部分附件，但要在第一次下载前检查全部已列出的附件。
    for asset in release["assets"]:
        name = asset["name"]
        require(name in ("SHA256SUMS", f"skills-{release['tag_name']}.zip")
                and name not in assets and asset["state"] == "uploaded", "附件重名、异常或上传未完成")
        check_asset_size(name, asset.get("size"))
        assets[name] = asset
    files = {}
    for name, asset in assets.items():
        content = repo.download(asset)
        require(len(content) == asset["size"] and
                asset["digest"] == "sha256:" + hashlib.sha256(content).hexdigest(), f"{name} 摘要不符")
        files[name] = content
    return files


def metadata(row):
    return {key: row[key] for key in FIELDS}


def should_promote(repo, version):
    # 仅首次正式发布或版本递增时更新 latest。
    current = repo.latest_version()
    if current is None:
        return True
    require(VERSION.fullmatch(current) and "-" not in current, "无法判断最新正式版")
    return tuple(map(int, version[1:].split("."))) > tuple(map(int, current[1:].split(".")))


def confirm_latest(repo, version):
    # 发布和附件已经回读成功，仅等待 GitHub 的 latest 视图更新。
    for attempt in range(3):
        if attempt:
            sleep(2 ** attempt)
        try:
            if repo.latest_version() == version:
                return
        except ValueError as error:
            raise ValueError(f"{version} 已发布，最新正式版核验待完成。{error}") from error
    raise ValueError(f"{version} 已发布，最新正式版标记核验待完成，请核对远端状态")


def publish(repo, spec, files, commit, oid, latest, author):
    version = spec["tag_name"]
    ref = tag_ref(version)
    verify_files(version, commit, files)

    def prepare():
        require(repo.ref(ref) == oid, f"{version} 标签发生变化")
        row = repo.release(version)
        if not row:
            row = repo.api("/releases", "POST", dict(spec, draft=True, target_commitish=commit))
        require(metadata(row) == spec, "发布标题、说明或预发布状态冲突")
        actual = read_assets(repo, row)
        require(all(files[k] == b for k, b in actual.items()), "已有附件冲突，拒绝覆盖")
        if row["draft"]:
            require(row["author"]["login"] == author, "同名草稿归属不同，保留草稿并停止")
            with tempfile.TemporaryDirectory() as tmp:
                for name in sorted(files.keys() - actual.keys()):
                    current = repo.release(version)
                    require(current and current["draft"] and current["id"] == row["id"]
                            and current["author"]["login"] == author and metadata(current) == spec
                            and repo.ref(ref) == oid, "上传前草稿或标签发生变化")
                    file = Path(tmp) / name
                    file.write_bytes(files[name])
                    repo.upload(version, file)
            draft = repo.release(version)
            require(draft and draft["draft"] and draft["id"] == row["id"]
                    and metadata(draft) == spec and read_assets(repo, draft) == files
                    and repo.ref(ref) == oid, "发布前复核失败，保留草稿")
        return row

    # 创建和上传可按缺失项重试。发布只提交一次，超时或后续回读失败时仅重试读取，
    # 不根据可能滞后的草稿视图再次 PATCH 或重算 make_latest。
    row = retry(prepare)
    promote = False
    if row["draft"]:
        promote = latest and not spec["prerelease"] and should_promote(repo, version)
        try:
            repo.api(f"/releases/{row['id']}", "PATCH",
                     {"draft": False, "make_latest": "true" if promote else "false"})
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            print("发布响应未确认，将只读核对结果。", file=sys.stderr)

    def verify_published():
        final = repo.release(version)
        require(final and not final["draft"] and final["published_at"] and final["id"] == row["id"]
                and metadata(final) == spec and read_assets(repo, final) == files
                and repo.ref(ref) == oid, "发布后回读失败，请核对草稿和标签再补跑")
        print(final["html_url"])
    retry(verify_published)
    if promote:
        confirm_latest(repo, version)


def sync_release(source, target, version, expected, author):
    ref = tag_ref(version)
    head = sync_main(source, target)
    oid = source.fetch(ref)
    commit = tag_commit(oid)
    require((not expected or commit == expected) and ancestor(commit, head), "标签与发布提交或 main 历史不符")
    row = source.release(version)
    require(row and row["published_at"] and not row["draft"], "组织版本尚未发布")
    files = read_assets(source, row)
    verify_files(version, commit, files)
    require(source.ref(ref) == oid, "组织标签发生变化")
    # 附件下载可能耗时。写标签前从目标重新获取 main，确保标签对应提交仍在其历史上。
    require(ancestor(commit, target.fetch(MAIN)), "个人 main 尚未包含发布提交，停止同步标签")
    ensure_tag(target, ref, oid)
    latest = not row["prerelease"] and source.latest_version() == version
    publish(target, metadata(row), files, commit, oid, latest, author)
    final = source.release(version)
    require(final and not final["draft"] and metadata(final) == metadata(row) and read_assets(source, final) == files
            and source.ref(ref) == target.ref(ref) == oid, "组织版本在镜像过程中发生变化")
    sync_main(source, target)


def context():
    require(os.environ.get("GITHUB_REPOSITORY") == SOURCE
            and os.environ.get("GITHUB_REPOSITORY_ID") == str(IDS[SOURCE])
            and os.environ.get("GITHUB_REF") == MAIN, "只允许组织仓库 main 执行")
    return Repository(SOURCE, os.environ["GH_TOKEN"])


def preflight(source, version, commit):
    ref = tag_ref(version)
    require(SHA.fullmatch(commit) and commit == os.environ["GITHUB_SHA"] == git("rev-parse", "HEAD"),
            "发布提交须为本次手动运行锁定的组织 main 完整 SHA")
    require(ancestor(commit, source.fetch(MAIN)), "发布提交已不在组织 main 历史上")
    readme = git("show", commit + ":README.md")
    require(re.search(r"^`" + re.escape(version) + r"` 收录了 \d+ 个", readme, re.M),
            "请先通过 PR 更新 README 版本")
    existing = source.ref(ref)
    if existing:
        require(source.fetch(ref) == existing and tag_commit(existing) == commit, "同名标签已指向其他提交")
    return existing


def confirmed_release_tag(source, version, commit, existing):
    ref = tag_ref(version)
    if existing is None:
        # 直接推送提交对象创建轻量标签。已有附注或签名标签沿用预检锁定的原对象。
        ensure_tag(source, ref, commit)
    oid = source.ref(ref)
    require(oid == (existing or commit), "发布标签对象发生变化")
    require(source.fetch(ref) == oid and tag_commit(oid) == commit, "发布标签未指向锁定提交")
    return oid


def main():
    action = sys.argv[1]
    source = context()
    version = os.environ.get("VERSION", "")
    commit = os.environ.get("COMMIT", "")
    if action == "sync":
        target = Repository(TARGET, os.environ.get("MIRROR_TOKEN", ""))
        if version:
            sync_release(source, target, version, commit, os.environ.get("MIRROR_AUTHOR", ""))
        else:
            sync_main(source, target)
        return

    require(action in ("plan", "publish") and os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch",
            "必须手动发版")
    existing = preflight(source, version, commit)
    spec = {"tag_name": version, "name": os.environ["TITLE"], "body": os.environ["NOTES"],
            "prerelease": "-beta." in version}
    require(spec["name"].strip() and spec["body"].strip(), "发布标题和说明不能为空")
    row = source.release(version)
    if action == "plan":
        # 已发布时只验证并同步。中断的正式构建应从原运行重跑失败任务，禁止重新生成附件。
        if row:
            require(existing and not row["draft"] and metadata(row) == spec,
                    "存在草稿或版本冲突，请在原运行中重跑失败任务")
            verify_files(version, commit, read_assets(source, row))
        else:
            require(not existing, "标签已存在，请在原运行中重跑失败任务")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print("build=" + ("false" if row else "true"), file=output)
        return

    folder = Path(sys.argv[2])
    files = read_build(folder, version)
    verify_files(version, commit, files, new_build=True)
    if not existing:
        require(not row, "同名 Release 存在但标签缺失")
    oid = confirmed_release_tag(source, version, commit, existing)
    publish(source, spec, files, commit, oid, not spec["prerelease"], "github-actions[bot]")


if __name__ == "__main__":
    main()
