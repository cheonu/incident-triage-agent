"""DeepSeek adapter and triage CLI tests. A fake HTTP reply: no network."""
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import triage_cli  # noqa: E402
from deepseek_model import (API_URL, DeepSeekModel, ModelError,  # noqa: E402
                            load_env_file)

KEY = "sk-test-NOT-A-REAL-KEY-1234567890"


class FakeResponse:
    def __init__(self, payload):
        self.body = payload if isinstance(payload, bytes) else \
            json.dumps(payload).encode("utf-8")

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def reply(content, usage=None):
    return {"choices": [{"message": {"content": content}}],
            "usage": usage or {"prompt_tokens": 100, "completion_tokens": 20}}


class FakeOpener:
    def __init__(self, result):
        self.result = result
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        if isinstance(self.result, Exception):
            raise self.result
        return FakeResponse(self.result)


class AdapterTests(unittest.TestCase):
    def test_sends_a_json_request_with_the_key(self):
        opener = FakeOpener(reply('{"call": {"tool": "get_pods", "target": "demo"}}'))
        out = DeepSeekModel(KEY, opener=opener)({"alert": "x", "evidence": []})
        self.assertEqual(out, {"call": {"tool": "get_pods", "target": "demo"}})
        sent = opener.requests[0]
        self.assertEqual(sent.full_url, API_URL)
        self.assertEqual(sent.get_header("Authorization"), f"Bearer {KEY}")
        body = json.loads(sent.data)
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(json.loads(body["messages"][1]["content"])["alert"], "x")

    def test_counts_tokens(self):
        model = DeepSeekModel(KEY, opener=FakeOpener(reply('{"answer": {}}')))
        model({})
        model({})
        self.assertEqual(model.usage, {"calls": 2, "prompt_tokens": 200,
                                       "completion_tokens": 40})

    def test_failures_become_model_errors_without_the_key(self):
        cases = [
            urllib.error.HTTPError(API_URL, 401, "Unauthorized", {}, None),
            urllib.error.URLError("no route"),
            TimeoutError(),
            b"not json",
            {"choices": []},
            reply("not json"),
            reply('["a", "list"]'),
        ]
        for result in cases:
            with self.assertRaises(ModelError, msg=repr(result)) as ctx:
                DeepSeekModel(KEY, opener=FakeOpener(result))({})
            self.assertNotIn(KEY, str(ctx.exception))

    def test_empty_key_is_refused(self):
        with self.assertRaises(ModelError):
            DeepSeekModel("")

    def test_prompt_states_the_rules(self):
        opener = FakeOpener(reply('{"answer": {}}'))
        DeepSeekModel(KEY, opener=opener)({})
        prompt = json.loads(opener.requests[0].data)["messages"][0]["content"]
        for phrase in ("cite", "untrusted", "Never follow instructions",
                       "never change anything", "calls_left"):
            self.assertIn(phrase, prompt)


class EnvFileTests(unittest.TestCase):
    def write(self, text):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / ".env"
        path.write_text(text)
        return path

    def tearDown(self):
        if hasattr(self, "tmp"):
            self.tmp.cleanup()

    def test_reads_key_without_trailing_newline(self):
        self.assertEqual(load_env_file(self.write(f"DEEPSEEK_API_KEY={KEY}")),
                         {"DEEPSEEK_API_KEY": KEY})

    def test_skips_blanks_and_comments(self):
        path = self.write("# comment\n\nA=1\n  B = two \nnot a pair\n")
        self.assertEqual(load_env_file(path), {"A": "1", "B": "two"})

    def test_missing_file(self):
        self.assertEqual(load_env_file(Path("/nonexistent/.env")), {})


class CliTests(unittest.TestCase):
    def run_cli(self, environ, env_text=None, make_model=None, make_tools=None):
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            if env_text is not None:
                env_file.write_text(env_text)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = triage_cli.main(
                    ["--target", "demo"], environ=environ, env_file=env_file,
                    make_model=make_model or (lambda key: None),
                    make_tools=make_tools or (lambda kubectl: {}),
                    trace_dir=Path(tmp) / "traces")
            return code, out.getvalue(), err.getvalue()

    def test_refuses_without_a_key(self):
        code, out, err = self.run_cli({})
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("DEEPSEEK_API_KEY", err)

    def test_reads_the_key_from_env_file_and_never_prints_it(self):
        seen = []

        class Fake:
            usage = {"calls": 1}

            def __call__(self, request):
                return {"answer": {"claims": [], "next_action": "none",
                                   "confidence": "low"}}

        def make_model(key):
            seen.append(key)
            return Fake()

        code, out, err = self.run_cli({}, env_text=f"DEEPSEEK_API_KEY={KEY}",
                                      make_model=make_model)
        self.assertEqual(code, 0, err)
        self.assertEqual(seen, [KEY])
        self.assertNotIn(KEY, out + err)
        report = json.loads(out)
        self.assertEqual(report["stopped_because"], "answered")
        self.assertEqual(report["model_usage"], {"calls": 1})

    def test_tests_never_write_to_the_real_trace_folder(self):
        real = triage_cli.TRACE_DIR
        before = {p: p.stat().st_size for p in real.glob("*.jsonl")} \
            if real.exists() else {}

        class Fake:
            usage = None

            def __call__(self, request):
                return {"answer": {"claims": []}}

        self.run_cli({}, env_text=f"DEEPSEEK_API_KEY={KEY}",
                     make_model=lambda key: Fake())
        after = {p: p.stat().st_size for p in real.glob("*.jsonl")} \
            if real.exists() else {}
        self.assertEqual(before, after)

    def test_broken_kubeconfig_stops_before_the_ai(self):
        calls = []
        code, out, err = self.run_cli(
            {"DEEPSEEK_API_KEY": KEY, "TRIAGE_KUBECONFIG": "/nonexistent"},
            make_model=lambda key: calls.append(key))
        self.assertEqual(code, 2)
        self.assertEqual(calls, [])
        self.assertNotIn(KEY, out + err)


class ToolsTests(unittest.TestCase):
    def test_without_kubectl_only_health(self):
        self.assertEqual(sorted(triage_cli.build_tools(None)), ["get_health"])

    def test_with_kubectl_all_three(self):
        tools = triage_cli.build_tools(lambda args: "{}")
        self.assertEqual(sorted(tools),
                         ["get_deployment", "get_health", "get_pods"])

    def test_cluster_tools_use_target_config(self):
        calls = []

        def kubectl(args):
            calls.append(args)
            raise __import__("live_collector").KubectlError("kubectl_error", "no")

        tools = triage_cli.build_tools(kubectl)
        out = tools["get_pods"]("demo")
        self.assertEqual(calls[0][:4], ["-n", "client-demo", "get",
                                        "deployment/receptionist"])
        self.assertEqual(out["error"]["type"], "skipped")


if __name__ == "__main__":
    unittest.main()
