"""Upload finished days of trace files to the GCS bucket, as the writer account.

  python3 upload_traces.py               # every finished day not yet uploaded
  python3 upload_traces.py --dry-run     # show what would be uploaded

Settings, from the environment or .env:
  TRIAGE_TRACE_BUCKET   for example gs://my-project-triage-traces
  TRIAGE_TRACE_WRITER   the service account email, for example
                        triage-trace-writer@my-project.iam.gserviceaccount.com

Each copy runs as the writer account through impersonation, so no key file
exists. The writer can only add files, never overwrite, so every upload gets
a new name. Only finished days (UTC date before today) are uploaded, each
once; a local list of uploaded days is kept in runs/traces/.uploaded.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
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


def finished_days(trace_dir: Path, today: str, done: set[str]) -> list[Path]:
    return [p for p in sorted(trace_dir.glob("*.jsonl"))
            if p.stem < today and p.stem not in done]


def main(argv: list[str] | None = None, *,
         environ: Mapping[str, str] | None = None,
         env_file: Path = HERE / ".env", trace_dir: Path = TRACE_DIR,
         runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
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

    for path in days:
        target = destination(bucket, path, when)
        if args.dry_run:
            print(f"would upload {path.name} -> {target}")
            continue
        # --if-generation-match=0: upload only if no object has this name.
        # Google checks it, so gcloud does not read the destination first,
        # which the add-only writer is not allowed to do.
        command = ["gcloud", "storage", "cp", "--if-generation-match=0",
                   f"--impersonate-service-account={writer}", str(path), target]
        try:
            result = runner(command, capture_output=True, text=True, timeout=120)
        except FileNotFoundError:
            print("gcloud was not found on PATH", file=sys.stderr)
            return 2
        except subprocess.TimeoutExpired:
            print(f"upload of {path.name} timed out", file=sys.stderr)
            return 1
        if result.returncode != 0:
            last = (result.stderr or "").strip().splitlines()[-1:] or ["no detail"]
            print(f"upload of {path.name} failed: {last[0][:300]}",
                  file=sys.stderr)
            return 1
        with ledger.open("a") as f:
            f.write(path.stem + "\n")
        print(f"uploaded {path.name} -> {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
