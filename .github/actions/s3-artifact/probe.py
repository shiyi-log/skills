"""Temporary, non-publishing acceptance test. Remove this entry point with #10."""
import hashlib
from email.utils import parsedate_to_datetime
import os
from pathlib import Path
import re
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import transfer

env = os.environ
OPERATIONS = {"small": "PutObject", "multipart": "CompleteMultipartUpload"}
S3_OPERATIONS = {"PutObject", "CreateMultipartUpload", "UploadPart", "CompleteMultipartUpload",
                 "AbortMultipartUpload", "HeadObject", "GetObject"}
S3_ERRORS = {
    "AccessDenied", "AuthorizationHeaderMalformed", "BadDigest", "ConditionalRequestConflict",
    "EntityTooLarge", "EntityTooSmall", "ExpiredToken", "IllegalLocationConstraintException",
    "InternalError", "InvalidAccessKeyId", "InvalidArgument", "InvalidDigest", "InvalidPart",
    "InvalidPartOrder", "InvalidRequest", "InvalidTag", "InvalidToken", "MalformedXML",
    "MissingContentLength", "NoSuchBucket", "NoSuchKey", "NoSuchUpload", "NotImplemented",
    "PermanentRedirect", "PreconditionFailed", "RequestTimeTooSkewed", "RequestTimeout",
    "ServiceUnavailable", "SignatureDoesNotMatch", "SlowDown", "TemporaryRedirect",
}


def report_response(model, http_response, parsed, **kwargs):
    # Observe the response before upload_file wraps it. Never log messages or headers.
    status = http_response.status_code
    if type(status) is not int or status < 300:
        return
    operation = model.name
    error = parsed.get("Error") if isinstance(parsed, dict) else None
    code = error.get("Code") if isinstance(error, dict) else None
    if type(operation) is not str or operation not in S3_OPERATIONS:
        operation = "Other"
    if status not in {301, 307, 400, 401, 403, 404, 405, 408, 409, 412, 413, 429, 500, 501, 502, 503, 504}:
        status = "Other"
    if type(code) is not str or code not in S3_ERRORS:
        code = "Other"
    print(f"S3 response: {operation} {status} {code}")


def check_context():
    _, prefix = transfer.scope()
    name = "skills-" + env["GITHUB_SHA"]
    if env.get("PROBE_MODE") not in OPERATIONS:
        raise ValueError("Expected a synthetic transfer mode")
    job = env.get("GITHUB_JOB")
    key, digest = env.get("ARTIFACT_ID", ""), env.get("ARTIFACT_SHA256", "")
    if job == "probe_upload":
        if env["GITHUB_RUN_ATTEMPT"] != "1" or key or digest:
            raise ValueError("No repeated producers or caller-supplied artifacts")
    elif job == "probe_download":
        if key != prefix + "1/" + name + ".zip" or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Expected the first producer's key and checksum")
    else:
        raise ValueError("Unexpected job")
    return name


def fixture(mode):
    # Stored without compression so even the repeated test bytes cross the multipart threshold.
    data = b"skills-probe\n" if mode == "small" else b"\x55" * (9 * 1024 * 1024)
    return {"probe.bin": data, "SHA256SUMS": (hashlib.sha256(data).hexdigest() + "  probe.bin\n").encode()}


class CheckConditionalWrite:
    """Run the same conditional write twice, observing service responses behind SDK wrappers."""

    def __init__(self, client, mode):
        self.client = client
        self.results = []
        self.multipart = mode == "multipart"
        self.aborts = []
        operation = OPERATIONS[mode]
        client.meta.events.register("after-call.s3." + operation, self.record)
        if self.multipart:
            client.meta.events.register("after-call.s3.AbortMultipartUpload", self.record_abort)

    def record(self, http_response, parsed, **kwargs):
        self.results.append((http_response.status_code, parsed.get("Error", {}).get("Code")))

    def record_abort(self, http_response, **kwargs):
        self.aborts.append(http_response.status_code)

    def upload_file(self, path, bucket, key, *, ExtraArgs):
        self.client.upload_file(path, bucket, key, ExtraArgs=ExtraArgs)
        if self.results != [(200, None)]:
            raise RuntimeError("Unexpected upload path")
        info = self.client.head_object(Bucket=bucket, Key=key)
        version = info.get("VersionId")
        if not version or version == "null" or info.get("Metadata") != ExtraArgs["Metadata"]:
            raise ValueError("Missing version or mismatched metadata")
        # Do not expose rule names, version identifiers or raw response headers.
        expiry = re.search(r'expiry-date="([^"]+)"', info.get("Expiration", ""))
        if expiry:
            print("Service expiry date (not proof of cleanup): " +
                  parsedate_to_datetime(expiry[1]).date().isoformat())
        else:
            print("No expiry date reported. Lifecycle remains unverified.")
        try:
            # The same bytes, key and metadata. Never retry with an unconditional write.
            self.client.upload_file(path, bucket, key, ExtraArgs=ExtraArgs)
        except Exception:
            if self.results == [(200, None), (412, "PreconditionFailed")]:
                if self.multipart and self.aborts != [204]:
                    raise RuntimeError("Multipart abort not confirmed") from None
                if self.client.head_object(Bucket=bucket, Key=key).get("VersionId") != version:
                    raise ValueError("Unexpected object version change") from None
                print("Verified conditional rejection of the duplicate write")
                return
            raise
        raise RuntimeError("Duplicate upload unexpectedly succeeded")


def main():
    name = check_context()
    mode = env["PROBE_MODE"]
    client = transfer.client()
    client.meta.events.register("after-call.s3", report_response)
    with tempfile.TemporaryDirectory(dir=env["RUNNER_TEMP"]) as tmp:
        folder = Path(tmp)
        target = folder / "received"
        env.update(ARTIFACT_NAME=name, ARTIFACT_PATH=str(target), ARTIFACT_PATTERN="",
                   ARTIFACT_LEVEL="0", ARTIFACT_DAYS="30")
        if env["GITHUB_JOB"] == "probe_upload":
            transfer.upload(CheckConditionalWrite(client, mode), folder, payload=fixture(mode))
        else:
            transfer.download(client, folder)
            if {p.name: p.read_bytes() for p in target.iterdir()} != fixture(mode):
                raise ValueError("Unexpected synthetic payload")
            print("Verified synthetic payload and original SHA-256 on attempt " + env["GITHUB_RUN_ATTEMPT"])


def cli():
    try:
        if sys.argv[1:] == ["--check-context"]:
            check_context()
        elif len(sys.argv) == 1:
            main()
        else:
            raise ValueError("Unexpected arguments")
    except Exception as exc:
        # SDK exceptions can contain request data. Never emit the underlying error.
        category = type(exc).__name__
        if category not in {"ClientError", "S3UploadFailedError", "RuntimeError", "ValueError",
                            "EndpointConnectionError", "ConnectTimeoutError", "ReadTimeoutError"}:
            category = "Other"
        raise SystemExit(f"Synthetic transfer failed ({category})") from None


if __name__ == "__main__":
    cli()
