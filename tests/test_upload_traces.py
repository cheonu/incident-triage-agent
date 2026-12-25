"""upload_traces tests: a fake gcloud, temp folders. No cloud, no network."""
import io
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import upload_traces as up  # noqa: E402

BUCKET = "gs://example-triage-traces"
WRITER = "triage-trace-writer@example.iam.gserviceaccount.com"
ENV = {"TRIAGE_TRACE_BUCKET": BUCKET, "TRIAGE_TRACE_WRITER": WRITER}
NOW = datetime(2026, 12, 25, 19, 5, 12, tzinfo=timezone.utc)


class FakeGcloud:
    def __init__(self, returncode=0, stderr=""):
        self.commands = []
        self.returncode, self.stderr = returncode, stderr

    def __call__(self, command, **kw):
        self.commands.append(command)
        return subprocess.CompletedProcess(command, self.returncode, "", self.stderr)


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        for day in ("2026-12-23", "2026-12-24", "2026-12-25"):
            (self.dir / f"{day}.jsonl").write_text('{"name": "triage"}\n')

    def tearDown(self):
        self.tmp.cleanup()

    def run_up(self, argv=(), environ=ENV, gcloud=None):
        gcloud = gcloud or FakeGcloud()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = up.main(list(argv), environ=environ,
                           env_file=self.dir / "no.env", trace_dir=self.dir,
                           runner=gcloud, clock=lambda: NOW)
        return code, gcloud, out.getvalue(), err.getvalue()

    def test_uploads_finished_days_only_as_the_writer(self):
        code, gcloud, out, _ = self.run_up()
        self.assertEqual(code, 0)
        self.assertEqual(len(gcloud.commands), 2)            # not today
        first = gcloud.commands[0]
        self.assertEqual(first[:3], ["gcloud", "storage", "cp"])
        self.assertIn(f"--impersonate-service-account={WRITER}", first)
        self.assertIn("--if-generation-match=0", first)
        self.assertEqual(first[-1], f"{BUCKET}/traces/2026-12-23/"
                                    "upload-20261225T190512Z.jsonl")

    def test_each_day_is_uploaded_once(self):
        self.run_up()
        code, gcloud, out, _ = self.run_up()
        self.assertEqual(gcloud.commands, [])
        self.assertIn("nothing to upload", out)

    def test_dry_run_changes_nothing(self):
        code, gcloud, out, _ = self.run_up(["--dry-run"])
        self.assertEqual(gcloud.commands, [])
        self.assertIn("would upload 2026-12-23.jsonl", out)
        self.assertFalse((self.dir / ".uploaded").exists())

    def test_failed_upload_is_not_marked_done(self):
        bad = FakeGcloud(returncode=1, stderr="ERROR: 403 Forbidden")
        code, _, _, err = self.run_up(gcloud=bad)
        self.assertEqual(code, 1)
        self.assertIn("403", err)
        self.assertFalse((self.dir / ".uploaded").exists())

    def test_refuses_without_settings(self):
        for environ in ({}, {"TRIAGE_TRACE_BUCKET": BUCKET},
                        {**ENV, "TRIAGE_TRACE_BUCKET": "my-bucket"},
                        {**ENV, "TRIAGE_TRACE_WRITER": "me@gmail.com"}):
            code, gcloud, _, _ = self.run_up(environ=environ)
            self.assertEqual(code, 2, environ)
            self.assertEqual(gcloud.commands, [])

    def test_names_never_repeat(self):
        a = up.destination(BUCKET, Path("2026-12-24.jsonl"), NOW)
        b = up.destination(BUCKET, Path("2026-12-24.jsonl"),
                           NOW.replace(second=13))
        self.assertNotEqual(a, b)


if __name__ == "__main__":
    unittest.main()
