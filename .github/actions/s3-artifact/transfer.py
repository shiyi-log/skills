"""Run-scoped private artifact transport. Credentials exist only in this step."""
import fnmatch
import glob
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import zipfile

env = os.environ

# Pin the approved repository variable without publishing the private bucket name.
BUCKET_SHA256 = "5704038f0cf1b9071b2bf1e656d256be9b7ff184fc8dd16f3e1532dbd705ac18"
REGION = "ap-southeast-1"
REPOSITORY_ID = "1503371727"
ROOT = f"skills/v1/{REPOSITORY_ID}/"


def scope():
    """Validate before OIDC and again at the point of storage access."""
    bucket = env.get("ARTIFACT_BUCKET", "")
    if (hashlib.sha256(bucket.encode()).hexdigest() != BUCKET_SHA256
            or env.get("ARTIFACT_REGION") != REGION):
        raise ValueError("Unapproved skills artifact destination")
    if (env.get("GITHUB_REPOSITORY") != "shiyi-work/skills"
            or env.get("GITHUB_REPOSITORY_ID") != REPOSITORY_ID
            or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
            or env.get("GITHUB_WORKFLOW_REF") != "shiyi-work/skills/.github/workflows/release.yml@refs/heads/main"
            or not re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA", ""))):
        raise ValueError("Expected the trusted skills release workflow")
    for field in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT"):
        if not re.fullmatch(r"[1-9][0-9]*", env.get(field, "")):
            raise ValueError("Invalid run or attempt")
    return bucket, ROOT + env["GITHUB_RUN_ID"] + "/"


def check_name(name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name):
        raise ValueError("Invalid artifact name")
    return name


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def member_parts(name):
    parts = name.split("/")
    if any(part in ("", ".", "..") or ":" in part or "\\" in part for part in parts):
        raise ValueError("Unsafe or nonportable archive path")
    return parts


def files(paths):
    selected, roots = set(), []
    for line in paths.splitlines():
        if not line.strip():
            continue
        path = Path(os.path.abspath(line.strip()))
        if glob.has_magic(str(path.parent)):
            raise ValueError("Only filename globs are supported")
        wildcard = glob.has_magic(path.name)
        base = path if not wildcard and path.is_dir() else path.parent
        roots.append(base)
        for item in base.glob(path.name) if wildcard else [path]:
            if item.is_symlink():
                raise ValueError("Symlink input is not allowed")
            for f in item.rglob("*") if item.is_dir() else [item]:
                if f.is_symlink():
                    raise ValueError("Refusing symlink inside artifact")
                if not f.is_file() or any(p.startswith(".") for p in f.relative_to(base).parts):
                    continue
                if not f.resolve().is_relative_to(base.resolve()):
                    raise ValueError("File leaves artifact root")
                selected.add(f)
    if selected:
        root = Path(os.path.commonpath(roots))
        for f in sorted(selected):
            if f.suffix.lower() in (".key", ".p12", ".pfx", ".jks", ".keystore") or f.name in ("id_rsa", "id_ed25519"):
                raise ValueError("Unexpected key material")
            relative = f.relative_to(root).as_posix()
            member_parts(relative)
            yield f, relative


def require_new_object(params, **kwargs):
    # upload_file does not expose the conditional-write header in ExtraArgs.
    params["IfNoneMatch"] = "*"


def protect_writes(client):
    for operation in ("PutObject", "CompleteMultipartUpload"):
        client.meta.events.register("before-parameter-build.s3." + operation, require_new_object)


def upload(s3, tmp, *, payload=None):
    bucket, prefix = scope()
    name = check_name(env["ARTIFACT_NAME"])
    key = prefix + env["GITHUB_RUN_ATTEMPT"] + "/" + name + ".zip"
    days = int(env["ARTIFACT_DAYS"])
    if days not in (1, 3, 7, 14, 30, 90):
        raise ValueError("Unsupported retention period")
    level = int(env["ARTIFACT_LEVEL"])
    archive = tmp / "artifact.zip"
    method = zipfile.ZIP_DEFLATED if level else zipfile.ZIP_STORED
    with zipfile.ZipFile(archive, "w", method, compresslevel=level) as z:
        if payload is not None:
            for filename, data in payload.items():
                z.writestr(filename, data)
        else:
            for f, relative in files(env["ARTIFACT_PATH"]):
                if f.samefile(archive):
                    continue
                z.write(f, relative)
        if not z.namelist():
            policy = env["ARTIFACT_MISSING"]
            if policy == "error":
                raise FileNotFoundError("No matching artifact files")
            if policy != "ignore":
                print("::warning::No matching artifact files")
            return
    sha = digest(archive)
    metadata = {"sha256": sha, "revision": env["GITHUB_SHA"]}
    s3.upload_file(str(archive), bucket, key, ExtraArgs={
        "Metadata": metadata, "Tagging": f"retention={days}",
        "ServerSideEncryption": "AES256", "ChecksumAlgorithm": "SHA256",
    })
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print("artifact-id=" + key, file=out)
        print("artifact-sha256=" + sha, file=out)
    print(f"Uploaded {key} (sha256 {sha})")


def keys(s3, *, all_runs=False):
    bucket, prefix = scope()
    if all_runs:
        prefix = ROOT
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            if not item["Key"].startswith(prefix):
                raise ValueError("Unexpected key outside the requested prefix")
            yield item["Key"]


def select(objects, prefix, attempt, name, pattern, exact):
    # A publisher-only retry must use the earlier successful build from this run.
    chosen = {}
    for key in objects:
        match = re.fullmatch(re.escape(prefix) + r"([1-9][0-9]*)/([^/]+)\.zip", key)
        if not match or int(match[1]) > attempt:
            continue
        label = check_name(match[2])
        if exact and key != exact or name and label != name:
            continue
        if pattern and not fnmatch.fnmatchcase(label, pattern):
            continue
        chosen[label] = max(chosen.get(label, (0, "")), (int(match[1]), key))
    if not chosen:
        raise FileNotFoundError("No matching objects in this workflow run")
    return {label: pair[1] for label, pair in sorted(chosen.items())}


def extract(archive, root, written):
    if root.is_symlink():
        raise ValueError("Refusing symlink extraction root")
    root = root.resolve()
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            # Producers write regular file entries only.
            if entry.is_dir() or (entry.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError("Unexpected archive entry type")
            parts = member_parts(entry.filename)
            target = root.joinpath(*parts)
            if target.resolve() != target or target in written:
                raise ValueError("Linked or duplicate output path")
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(entry) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            written.add(target)


def require_clean_destination(dest):
    if dest.is_symlink() or (dest.exists() and (not dest.is_dir() or any(dest.iterdir()))):
        raise ValueError("Download requires a new or empty directory")


def download(s3, tmp):
    bucket, prefix = scope()
    name, exact = env["ARTIFACT_NAME"], env["ARTIFACT_ID"]
    pattern = env["ARTIFACT_PATTERN"]
    expected = env.get("ARTIFACT_SHA256", "")
    if bool(exact) != bool(expected) or (expected and not re.fullmatch(r"[a-f0-9]{64}", expected)):
        raise ValueError("An exact object key requires its producer's SHA-256 and vice versa")
    if not name and not pattern and not exact:
        raise ValueError("An artifact name, key or explicit pattern is required")
    dest = Path(env["ARTIFACT_PATH"])
    require_clean_destination(dest)
    # Validate an exact key against the same run/attempt rules without listing the bucket.
    candidates = (exact,) if exact else keys(s3)
    objects = select(candidates, prefix, int(env["GITHUB_RUN_ATTEMPT"]), name, pattern, exact)
    flat = bool(name or exact or env["ARTIFACT_MERGE"].lower() == "true")
    written = set()
    for label, key in objects.items():
        archive = tmp / "artifact.zip"
        info = s3.head_object(Bucket=bucket, Key=key).get("Metadata") or {}
        if not re.fullmatch(r"[a-f0-9]{64}", info.get("sha256", "")):
            raise ValueError("Missing or invalid SHA-256 metadata")
        if info.get("revision") != env["GITHUB_SHA"]:
            raise ValueError("Artifact revision mismatch")
        if expected and info["sha256"] != expected:
            raise ValueError("Metadata differs from the prepared artifact checksum")
        s3.download_file(bucket, key, str(archive))
        if digest(archive) != (expected or info["sha256"]):
            raise ValueError("Artifact checksum mismatch")
        if not written:
            require_clean_destination(dest)
        extract(archive, dest if flat else dest / label, written)
        print("Verified " + key)


def client():
    if not all(env.get(k) for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN")):
        raise ValueError("Missing temporary AWS credentials")
    sys.path.insert(0, env["ARTIFACT_LIB"])
    import boto3
    from botocore.config import Config
    s3 = boto3.client("s3", region_name=REGION,
                      config=Config(ignore_configured_endpoint_urls=True,
                                    retries={"mode": "standard", "max_attempts": 4}))
    protect_writes(s3)
    return s3


def release_payload(folder):
    # Only transport the two verified release files. Never archive the runner directory.
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    try:
        from tools import delivery
    finally:
        sys.path.pop(0)
    packages = list(folder.glob("skills-v*.zip"))
    if len(packages) != 1:
        raise ValueError("Expected one release ZIP")
    version = packages[0].stem.removeprefix("skills-")
    if not delivery.VERSION.fullmatch(version):
        raise ValueError("Invalid release version")
    payload = delivery.read_build(folder, version)
    delivery.verify_files(version, env["GITHUB_SHA"], payload, new_build=True)
    return payload


class ExistingArtifact(RuntimeError):
    def __init__(self, run):
        if not re.fullmatch(r"[1-9][0-9]*", run):
            raise ValueError("Invalid original run")
        super().__init__(f"Bundle already exists, re-run the failed jobs of run {run}")


def main():
    _, prefix = scope()
    op = env["ARTIFACT_OP"]
    name = "skills-" + env["GITHUB_SHA"]
    if op in ("upload", "check-new"):
        if env.get("GITHUB_JOB") != "prepare" or env.get("ARTIFACT_NAME") != name:
            raise ValueError("Unexpected producer or artifact name")
    elif op == "download":
        if (env.get("GITHUB_JOB") != "publish" or not env.get("ARTIFACT_ID")
                or not re.fullmatch(r"[0-9a-f]{64}", env.get("ARTIFACT_SHA256", ""))):
            raise ValueError("Publishing requires the prepared artifact key and SHA-256")
        select([env["ARTIFACT_ID"]], prefix, int(env["GITHUB_RUN_ATTEMPT"]), name, "", env["ARTIFACT_ID"])
    else:
        raise ValueError("Invalid artifact operation")
    if op == "check-new":
        # Optional discovery is restricted to this project. The release path never lists.
        for key in keys(client(), all_runs=True):
            match = re.fullmatch(r"([1-9][0-9]*)/[1-9][0-9]*/" + re.escape(name + ".zip"),
                                 key.removeprefix(ROOT))
            if match:
                raise ExistingArtifact(match[1])
        return
    path = Path(env["ARTIFACT_PATH"])
    if path != Path(env["RUNNER_TEMP"]) / "release" or path.is_symlink():
        raise ValueError("Expected the release staging directory")
    with tempfile.TemporaryDirectory(dir=env["RUNNER_TEMP"]) as folder:
        if op == "upload":
            if env.get("ARTIFACT_DAYS") != "30":
                raise ValueError("Expected 30-day release retention")
            payload = release_payload(path)
            upload(client(), Path(folder), payload=payload)
        else:
            download(client(), Path(folder))


def cli():
    if sys.argv[1:] == ["--check-context"]:
        scope()
        return
    if sys.argv[1:]:
        raise SystemExit("Unexpected artifact command")
    # SDK exceptions can contain bucket names, local paths and signed URLs.
    try:
        main()
    except ExistingArtifact as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        operation = env.get("ARTIFACT_OP")
        stage = operation if operation in ("upload", "download", "check-new") else "transfer"
        raise SystemExit(f"Artifact {stage} failed ({type(exc).__name__})") from None


if __name__ == "__main__":
    cli()
