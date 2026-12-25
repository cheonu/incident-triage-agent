"""Upload finished days of trace files to the GCS bucket, as the writer account.

  python3 upload_traces.py               # every finished day not yet uploaded
  python3 upload_traces.py --dry-run     # show what would be uploaded

Settings, from the environment or .env:
  TRIAGE_TRACE_BUCKET   for example gs://my-project-triage-traces
  TRIAGE_TRACE_WRITER   the service account email, for example
                        triage-trace-writer@my-project.iam.gserviceaccount.com

Each upload runs as the writer account through impersonation, so no key
file exists: gcloud hands out a token that lasts about an hour, kept in
memory only, never printed or saved. The file goes straight to the storage
API with ifGenerationMatch=0 ("only if this name is new"), which needs only
the create permission the add-only writer has. Every upload gets a new name. Only finished days (UTC date before today) are uploaded, each
once; a local list of uploaded days is kept in runs/traces/.uploaded.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from deepseek_model import load_env_file

HERE = Path(__file__).resolve().parent
TRACE_DIR = HERE / "runs" / "traces"
BUCKET_ENV = "TRIAGE_TRACE_BUCKET"
WRITER_ENV = "TRIAGE_TRACE_WRITER"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def destination(bucket: str, path: Path, when: datetime) -> str:
    """A name never used before: the day, then the moment of upload."""
    stamp = when.strftime("%Y%m%dT%H%M%SZ")
    return f"{bucket.rstrip('/')}/traces/{path.stem}/upload-{stamp}.jsonl"


UPLOAD_URL = "https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o"


class UploadError(Exception):
    """An upload step failed. The message never contains the token."""


def writer_token(writer: str, runner: Callable[..., subprocess.CompletedProcess]
                 ) -> str:
    """A short-lived token for the writer account. Never printed."""
    try:
        result = runner(["gcloud", "auth", "print-access-token",
                         f"--impersonate-service-account={writer}"],
                        capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise UploadError("gcloud was not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise UploadError("gcloud took too long to hand out a token") from None
    token = (result.stdout or "").strip()
    if result.returncode != 0 or not token:
        last = (result.stderr or "").strip().splitlines()[-1:] or ["no detail"]
        raise UploadError(f"could not borrow the writer account: {last[0][:300]}")
    return token


def upload_one(path: Path, target: str, token: str, *,
               opener: Callable[..., object] = urllib.request.urlopen) -> None:
    """Create target from path, only if no object has that name yet."""
    bucket, _, name = target.removeprefix("gs://").partition("/")
    query = urllib.parse.urlencode({"uploadType": "media", "name": name,
                                    "ifGenerationMatch": "0"})
    request = urllib.request.Request(
        UPLOAD_URL.format(bucket=urllib.parse.quote(bucket)) + "?" + query,
        data=path.read_bytes(), method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/x-ndjson"})
    try:
        with opener(request, timeout=120) as response:
            json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        reason = {403: "the writer is not allowed to add this file",
                  412: "a file with this name already exists"}.get(exc.code, "")
        raise UploadError(f"storage said HTTP {exc.code} {reason}".strip()) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UploadError(f"could not reach Google Cloud Storage: "
                          f"{type(exc).__name__}") from None


def finished_days(trace_dir: Path, today: str, done: set[str]) -> list[Path]:
    return [p for p in sorted(trace_dir.glob("*.jsonl"))
            if p.stem < today and p.stem not in done]


def main(argv: list[str] | None = None, *,
         environ: Mapping[str, str] | None = None,
         env_file: Path = HERE / ".env", trace_dir: Path = TRACE_DIR,
         runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
         opener: Callable[..., object] = urllib.request.urlopen,
         clock: Callable[[], datetime] = now_utc) -> int:
    parser = argparse.ArgumentParser(description="Upload finished trace days.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    environ = os.environ if environ is None else environ
    from_file = load_env_file(env_file)
    bucket = environ.get(BUCKET_ENV) or from_file.get(BUCKET_ENV)
    writer = environ.get(WRITER_ENV) or from_file.get(WRITER_ENV)
    if not bucket or not bucket.startswith("gs://"):
        print(f"{BUCKET_ENV} is not set to a gs:// bucket", file=sys.stderr)
        return 2
    if not writer or not writer.endswith(".iam.gserviceaccount.com"):
        print(f"{WRITER_ENV} is not set to a service account email",
              file=sys.stderr)
        return 2

    ledger = trace_dir / ".uploaded"
    done = set(ledger.read_text().split()) if ledger.is_file() else set()
    when = clock()
    days = finished_days(trace_dir, when.strftime("%Y-%m-%d"), done)
    if not days:
        print("nothing to upload: no finished day that is not uploaded yet")
        return 0

    if args.dry_run:
        for path in days:
            print(f"would upload {path.name} -> {destination(bucket, path, when)}")
        return 0

    try:
        token = writer_token(writer, runner)
    except UploadError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    for path in days:
        target = destination(bucket, path, when)
        try:
            upload_one(path, target, token, opener=opener)
        except UploadError as exc:
            print(f"upload of {path.name} failed: {exc}", file=sys.stderr)
            return 1
        with ledger.open("a") as f:
            f.write(path.stem + "\n")
        print(f"uploaded {path.name} -> {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
