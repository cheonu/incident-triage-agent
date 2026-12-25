"""show_trace tests: write a real trace, then render it."""
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import show_trace  # noqa: E402
from tracing import file_tracer_provider, open_private  # noqa: E402
from triage import triage  # noqa: E402
from tests.test_triage import FakeAI, answer, fake_tools  # noqa: E402


def write_runs(path, *ais):
    stream = open_private(path)
    provider = file_tracer_provider(stream)
    for ai in ais:
        triage("demo looks down", "demo", model=ai, tools=fake_tools([]),
               tracer=provider.get_tracer("t"))
    provider.shutdown()
    stream.close()


class ShowTraceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def show(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = show_trace.main(list(argv), trace_dir=self.dir)
        return code, out.getvalue()

    def test_tree_of_the_latest_run(self):
        write_runs(self.dir / "2026-12-25.jsonl",
                   FakeAI(answer()),
                   FakeAI({"call": {"tool": "get_pods", "target": "demo"}},
                          answer({"text": "x", "cites": ["E4"]})))
        code, out = self.show()
        self.assertEqual(code, 0)
        self.assertIn("2 run(s)", out)
        self.assertIn("asked for get_pods demo", out)
        self.assertIn("-> E4", out)
        self.assertEqual(out.count("triage demo"), 1)
        self.assertTrue(out.rstrip().splitlines()[-4].startswith("└──"))

    def test_all_runs(self):
        write_runs(self.dir / "2026-12-25.jsonl", FakeAI(answer()), FakeAI(answer()))
        _, out = self.show("--all")
        self.assertEqual(out.count("triage demo"), 2)

    def test_newest_file_is_chosen(self):
        write_runs(self.dir / "2026-12-24.jsonl", FakeAI(answer()))
        write_runs(self.dir / "2026-12-25.jsonl", FakeAI(answer()))
        _, out = self.show()
        self.assertIn("2026-12-25.jsonl", out)

    def test_ai_error_is_shown(self):
        write_runs(self.dir / "2026-12-25.jsonl", FakeAI(RuntimeError("x")))
        _, out = self.show()
        self.assertIn("error RuntimeError", out)

    def test_no_files(self):
        code, _ = self.show()
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
