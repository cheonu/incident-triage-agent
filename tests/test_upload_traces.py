"""upload_traces tests: a fake gcloud, temp folders. No cloud, no network."""
import io
import subprocess
import urllib.error
import urllib.parse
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


TOKEN = "ya29.FAKE-SHORT-LIVED-TOKEN-0123456789"


class FakeGcloud:
    """Answers 'gcloud auth print-access-token'."""

    def __init__(self, returncode=0, stderr=""):
        self.commands = []
        self.returncode, self.stderr = returncode, stderr

    def __call__(self, command, **kw):
        self.commands.append(command)
        out = TOKEN + "\n" if self.returncode == 0 else ""
        return subprocess.CompletedProcess(command, self.returncode, out,
                                           self.stderr)


class FakeStorage:
    """Records upload requests, answers with a status."""

    def __init__(self, status=200):
        self.requests = []
        self.status = status

    def __call__(self, request, timeout):
        self.requests.append(request)
        if self.status != 200:
            raise urllib.error.HTTPError(request.full_url, self.status, "x", {}, None)

        class Response:
            def read(self):
                return b'{"name": "x"}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False
        return Response()


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        for day in ("2026-12-23", "2026-12-24", "2026-12-25"):
            (self.dir / f"{day}.jsonl").write_text('{"name": "triage"}\n')

    def tearDown(self):
        self.tmp.cleanup()

    def run_up(self, argv=(), environ=ENV, gcloud=None, storage=None):
        self.gcloud = gcloud or FakeGcloud()
        self.storage = storage or FakeStorage()
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = up.main(list(argv), environ=environ,
                           env_file=self.dir / "no.env", trace_dir=self.dir,
                           runner=self.gcloud, opener=self.storage,
                           clock=lambda: NOW)
        return code, out.getvalue(), err.getvalue()

    def test_borrows_the_writer_once(self):
        self.run_up()
        self.assertEqual(self.gcloud.commands, [[
            "gcloud", "auth", "print-access-token",
            f"--impersonate-service-account={WRITER}"]])

    def test_uploads_finished_days_only(self):
        code, out, _ = self.run_up()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.storage.requests), 2)        # not today
        first = self.storage.requests[0]
        query = urllib.parse.parse_qs(urllib.parse.urlparse(first.full_url).query)
        self.assertEqual(query["name"], ["traces/2026-12-23/upload-20261225T190512Z.jsonl"])
        self.assertEqual(query["ifGenerationMatch"], ["0"])
        self.assertIn("/b/example-triage-traces/o", first.full_url)
        self.assertEqual(first.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(first.data, b'{"name": "triage"}\n')

    def test_token_is_never_printed(self):
        for storage in (FakeStorage(), FakeStorage(403), FakeStorage(412)):
            _, out, err = self.run_up(storage=storage)
            self.assertNotIn(TOKEN, out + err)

    def test_each_day_is_uploaded_once(self):
        self.run_up()
        code, out, _ = self.run_up()
        self.assertEqual(self.storage.requests, [])
        self.assertIn("nothing to upload", out)

    def test_dry_run_sends_nothing(self):
        code, out, _ = self.run_up(["--dry-run"])
        self.assertEqual((self.gcloud.commands, self.storage.requests), ([], []))
        self.assertIn("would upload 2026-12-23.jsonl", out)
        self.assertFalse((self.dir / ".uploaded").exists())

    def test_refused_upload_is_not_marked_done(self):
        code, _, err = self.run_up(storage=FakeStorage(403))
        self.assertEqual(code, 1)
        self.assertIn("not allowed", err)
        self.assertFalse((self.dir / ".uploaded").exists())

    def test_existing_name_is_never_overwritten(self):
        code, _, err = self.run_up(storage=FakeStorage(412))
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)

    def test_cannot_borrow_the_writer(self):
        code, _, err = self.run_up(gcloud=FakeGcloud(1, "ERROR: Permission denied"))
        self.assertEqual(code, 2)
        self.assertIn("could not borrow", err)
        self.assertEqual(self.storage.requests, [])

    def test_refuses_without_settings(self):
        for environ in ({}, {"TRIAGE_TRACE_BUCKET": BUCKET},
                        {**ENV, "TRIAGE_TRACE_BUCKET": "my-bucket"},
                        {**ENV, "TRIAGE_TRACE_WRITER": "me@gmail.com"}):
            code, _, _ = self.run_up(environ=environ)
            self.assertEqual(code, 2, environ)
            self.assertEqual((self.gcloud.commands, self.storage.requests), ([], []))

    def test_names_never_repeat(self):
        a = up.destination(BUCKET, Path("2026-12-24.jsonl"), NOW)
        b = up.destination(BUCKET, Path("2026-12-24.jsonl"),
                           NOW.replace(second=13))
        self.assertNotEqual(a, b)


if __name__ == "__main__":
    unittest.main()
