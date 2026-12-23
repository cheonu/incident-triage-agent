"""Unit 2c tests. A fake kubectl serves the committed fixtures: no cluster."""
import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import live_collector  # noqa: E402
import dataclasses  # noqa: E402
from targets import TARGETS  # noqa: E402
from live_collector import (KubectlError, collect_target,  # noqa: E402
                            run_kubectl)
from k8s_reader import read_deployment  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
KEYS = {"target", "host", "namespace", "deployment", "pods", "logs", "errors",
        "cluster_state"}
LOG_TEXT = (
    "2026-12-16T15:59:01Z 2026-12-16 10:59:01.123 | INFO     | a:b:1 - ok\n"
    "2026-12-16T15:59:02Z 2026-12-16 10:59:02.123 | INFO     | "
    "pipeline.llm_brain:run:96 - caller: my name is John, 519-555-0148\n"
    "2026-12-16T15:59:03Z 2026-12-16 10:59:03.123 | ERROR    | "
    "app.main:sms:639 - SMS to 5195550148 rejected\n")


def deploy_args(ns):
    return ["-n", ns, "get", "deployment/receptionist", "-o", "json"]


def pods_args(ns, selector):
    return ["-n", ns, "get", "pods", "-l", selector, "-o", "json"]


def logs_args(ns, container="receptionist"):
    return ["-n", ns, "logs", "deployment/receptionist", "-c",
            container, "--since=1h", "--tail=5000", "--timestamps"]


class FakeKubectl:
    """Answers the three expected commands from fixture files."""

    def __init__(self, env, ns, selector, overrides=None):
        self.calls = []
        self.answers = {
            tuple(deploy_args(ns)):
                (FIXTURES / env / "deployment.json").read_text(),
            tuple(pods_args(ns, selector)):
                (FIXTURES / env / "pods.json").read_text(),
            tuple(logs_args(ns)): LOG_TEXT,
        }
        self.answers.update(overrides or {})

    def __call__(self, args):
        self.calls.append(list(args))
        answer = self.answers.get(tuple(args))
        if answer is None:
            raise AssertionError(f"unexpected kubectl call: {args}")
        if isinstance(answer, Exception):
            raise answer
        return answer


class Clock:
    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        return f"2026-12-16T16:00:{self.n:02d}Z"


def prod(overrides=None):
    fake = FakeKubectl("prod", "default", "app=receptionist", overrides)
    return collect_target(TARGETS["production"], kubectl=fake,
                        clock=Clock()), fake


class TargetsTests(unittest.TestCase):
    def test_no_host_table_of_its_own(self):
        # One table, in targets.py. live_collector must not keep a copy.
        self.assertIs(live_collector.TARGETS, TARGETS)
        self.assertFalse(hasattr(live_collector, "collect_host"))

    def test_unknown_identifier_fetches_nothing(self):
        fake = FakeKubectl("prod", "default", "app=receptionist")
        with self.assertRaises(KeyError):
            live_collector.run(["production", "staging"], kubectl=fake,
                               clock=Clock())
        self.assertEqual(fake.calls, [])

    def test_collect_target_has_no_defaults(self):
        import inspect
        params = inspect.signature(collect_target).parameters.values()
        self.assertTrue(all(p.default is inspect.Parameter.empty
                            for p in params))


class CollectHostHappyPathTests(unittest.TestCase):
    def test_prod_all_three_sources(self):
        r, fake = prod()
        self.assertEqual(set(r), KEYS)
        self.assertEqual((r["target"], r["host"], r["namespace"],
                          r["errors"]),
                         ("production", "cananswer.ca", "default", []))
        self.assertEqual(r["deployment"]["revision"], 80)
        self.assertEqual(r["pods"]["pod_count"], 1)
        self.assertEqual(r["logs"]["dropped_by_reason"], {"conversation": 1})

    def test_exact_commands_in_order(self):
        _, fake = prod()
        self.assertEqual(fake.calls, [
            deploy_args("default"),
            pods_args("default", "app=receptionist"),
            logs_args("default")])

    def test_demo_uses_deployment_selector(self):
        selector = "app=receptionist-demo,client=demo"
        fake = FakeKubectl("demo", "client-demo", selector)
        r = collect_target(TARGETS["demo"], kubectl=fake,
                         clock=Clock())
        self.assertEqual(fake.calls[1], pods_args("client-demo", selector))
        self.assertEqual(r["pods"]["pods"][0]["restart_count"], 1)

    def test_each_source_has_its_own_fetch_time(self):
        r, _ = prod()
        self.assertEqual(r["deployment"]["collected_at"],
                         "2026-12-16T16:00:01Z")
        self.assertEqual(r["pods"]["collected_at"], "2026-12-16T16:00:02Z")
        self.assertEqual(r["logs"]["collected_at"], "2026-12-16T16:00:03Z")

    def test_deployment_matches_reader_exactly(self):
        r, _ = prod()
        raw = json.loads((FIXTURES / "prod" / "deployment.json").read_text())
        self.assertEqual(r["deployment"],
                         read_deployment(raw,
                                         collected_at="2026-12-16T16:00:01Z",
                                         container_name="receptionist"))

    def test_caller_text_never_in_record(self):
        dumped = json.dumps(prod()[0])
        for secret in ("John", "519-555", "5195550148"):
            self.assertNotIn(secret, dumped)


class ContainerNameWiringTests(unittest.TestCase):
    def test_container_name_reaches_logs_and_both_readers(self):
        fake = FakeKubectl("prod", "default", "app=receptionist",
                           {tuple(logs_args("default", "api")): LOG_TEXT})
        config = dataclasses.replace(TARGETS["production"],
                                     container_name="api")
        r = collect_target(config, kubectl=fake, clock=Clock())
        self.assertEqual(fake.calls[2], logs_args("default", "api"))
        self.assertEqual(r["deployment"]["container_name"], "api")
        self.assertEqual(r["pods"]["container_name"], "api")

    def test_run_passes_the_config_object_itself(self):
        seen = []
        real = live_collector.collect_target

        def spy(config, *, kubectl, clock):
            seen.append(config)
            return real(config, kubectl=kubectl, clock=clock)

        fake = FakeKubectl("prod", "default", "app=receptionist")
        live_collector.collect_target = spy
        try:
            doc = live_collector.run(["production"], kubectl=fake,
                                     clock=Clock())
        finally:
            live_collector.collect_target = real
        self.assertEqual(len(seen), 1)
        self.assertIs(seen[0], TARGETS["production"])
        self.assertEqual(doc["results"][0]["target"], "production")

    def test_every_value_comes_from_config(self):
        calls = []

        def kubectl(args):
            calls.append(args)
            if args[2] == "get" and args[3].startswith("deployment/"):
                return (FIXTURES / "prod" / "deployment.json").read_text()
            raise KubectlError("kubectl_error", "stop")

        config = dataclasses.replace(
            TARGETS["production"], namespace="client-x",
            workload="api-server", container_name="api")
        r = collect_target(config, kubectl=kubectl, clock=Clock())
        self.assertEqual([c[:2] for c in calls], [["-n", "client-x"]] * 3)
        self.assertEqual(calls[0][3], "deployment/api-server")
        self.assertEqual(calls[2][3:6], ["deployment/api-server", "-c", "api"])
        self.assertEqual((r["target"], r["host"], r["namespace"]),
                         ("production", "cananswer.ca", "client-x"))
        self.assertEqual(r["deployment"]["container_name"], "api")


class FetchFunctionTests(unittest.TestCase):
    """Each source can be fetched alone. The MCP tools call these directly."""

    common = {"namespace": "default", "container_name": "receptionist",
              "clock": Clock()}

    def fake(self, overrides=None):
        return FakeKubectl("prod", "default", "app=receptionist", overrides)

    def test_each_returns_result_and_error_only(self):
        fake = self.fake()
        for step in (
                live_collector.fetch_deployment(workload="receptionist",
                                                kubectl=fake, **self.common),
                live_collector.fetch_pods(selector="app=receptionist",
                                          kubectl=fake, **self.common),
                live_collector.fetch_logs(workload="receptionist",
                                          kubectl=fake, **self.common)):
            self.assertEqual(set(step), {"result", "error"})
            self.assertIsNotNone(step["result"])
            self.assertIsNone(step["error"])

    def test_pods_alone_with_no_selector_runs_nothing(self):
        fake = self.fake()
        step = live_collector.fetch_pods(selector=None, kubectl=fake,
                                         **self.common)
        self.assertEqual(fake.calls, [])
        self.assertIsNone(step["result"])
        self.assertEqual(step["error"]["type"], "skipped")

    def test_logs_failure_alone(self):
        fake = self.fake({tuple(logs_args("default")):
                          KubectlError("timeout", "slow")})
        step = live_collector.fetch_logs(workload="receptionist", kubectl=fake,
                                         **self.common)
        self.assertEqual(step, {"result": None, "error": {
            "source": "logs", "type": "timeout", "message": "slow"}})

    def test_workload_reaches_the_command(self):
        calls = []

        def kubectl(args):
            calls.append(args)
            raise KubectlError("kubectl_error", "not found")

        live_collector.fetch_deployment(workload="api", kubectl=kubectl,
                                        **self.common)
        live_collector.fetch_logs(workload="api", kubectl=kubectl,
                                  **self.common)
        self.assertEqual([c[3] for c in calls],
                         ["deployment/api", "deployment/api"])

    def test_selector_string(self):
        self.assertIsNone(live_collector.selector_string(None))
        self.assertIsNone(live_collector.selector_string({"selector": None}))
        self.assertEqual(live_collector.selector_string(
            {"selector": {"client": "demo", "app": "receptionist-demo"}}),
            "app=receptionist-demo,client=demo")


class CollectHostFailureTests(unittest.TestCase):
    def test_deployment_fails_pods_skipped_logs_still_run(self):
        r, fake = prod({tuple(deploy_args("default")):
                        KubectlError("kubectl_error", "Forbidden")})
        self.assertIsNone(r["deployment"])
        self.assertIsNone(r["pods"])
        self.assertIsNotNone(r["logs"])
        self.assertEqual([(e["source"], e["type"]) for e in r["errors"]],
                         [("deployment", "kubectl_error"),
                          ("pods", "skipped")])
        self.assertNotIn("get", [c[2] for c in fake.calls if "pods" in c])

    def test_deployment_bad_json(self):
        r, _ = prod({tuple(deploy_args("default")): "not json {"})
        self.assertEqual([(e["source"], e["type"]) for e in r["errors"]],
                         [("deployment", "invalid_response"),
                          ("pods", "skipped")])

    def test_deployment_wrong_shape(self):
        pods_text = (FIXTURES / "prod" / "pods.json").read_text()
        r, _ = prod({tuple(deploy_args("default")): pods_text})
        self.assertEqual(r["errors"][0]["type"], "invalid_response")
        self.assertIn("Deployment", r["errors"][0]["message"])

    def test_no_selector_skips_pods(self):
        raw = json.loads((FIXTURES / "prod" / "deployment.json").read_text())
        del raw["spec"]["selector"]
        r, fake = prod({tuple(deploy_args("default")): json.dumps(raw)})
        self.assertIsNotNone(r["deployment"])
        self.assertIsNone(r["pods"])
        self.assertEqual(r["errors"],
                         [{"source": "pods", "type": "skipped",
                           "message": "no selector from the Deployment"}])
        self.assertEqual(len(fake.calls), 2)  # deployment and logs only

    def test_pods_timeout(self):
        r, _ = prod({tuple(pods_args("default", "app=receptionist")):
                     KubectlError("timeout", "kubectl did not finish")})
        self.assertIsNone(r["pods"])
        self.assertIsNotNone(r["deployment"])
        self.assertIsNotNone(r["logs"])
        self.assertEqual(r["errors"][0]["type"], "timeout")

    def test_pods_wrong_shape(self):
        r, _ = prod({tuple(pods_args("default", "app=receptionist")): "{}"})
        self.assertEqual(r["errors"][0]["source"], "pods")
        self.assertEqual(r["errors"][0]["type"], "invalid_response")

    def test_logs_failure(self):
        r, _ = prod({tuple(logs_args("default")):
                     KubectlError("kubectl_error", "container not found")})
        self.assertIsNone(r["logs"])
        self.assertEqual(r["errors"],
                         [{"source": "logs", "type": "kubectl_error",
                           "message": "container not found"}])

    def test_every_failure_keeps_full_shape(self):
        boom = KubectlError("kubectl_missing", "kubectl was not found")
        r, _ = prod({tuple(deploy_args("default")): boom,
                     tuple(logs_args("default")): boom})
        self.assertEqual(set(r), KEYS)
        self.assertEqual((r["deployment"], r["pods"], r["logs"]),
                         (None, None, None))
        json.dumps(r)


class RunKubectlTests(unittest.TestCase):
    def test_refuses_write_verbs_without_running(self):
        runner = mock.Mock()
        for verb in ("delete", "apply", "exec", "patch", "scale"):
            with self.assertRaises(ValueError):
                run_kubectl(["-n", "default", verb, "pod/x"],
                            kubeconfig="k", runner=runner)
        runner.assert_not_called()

    def test_uses_given_kubeconfig(self):
        runner = mock.Mock(return_value=mock.Mock(stdout="{}"))
        run_kubectl(deploy_args("default"), kubeconfig="/k/triage",
                    runner=runner)
        command = runner.call_args.args[0]
        self.assertEqual(command[:3], ["kubectl", "--kubeconfig", "/k/triage"])

    def test_error_uses_stderr_never_stdout(self):
        exc = subprocess.CalledProcessError(
            1, "kubectl", output="caller: John 5195550148",
            stderr="Error from server (Forbidden)")
        with self.assertRaises(KubectlError) as ctx:
            run_kubectl(logs_args("default"), kubeconfig="k",
                        runner=mock.Mock(side_effect=exc))
        self.assertEqual(ctx.exception.message,
                         "Error from server (Forbidden)")
        self.assertNotIn("John", ctx.exception.message)

    def test_timeout_and_missing_kubectl(self):
        for side_effect, kind in (
                (subprocess.TimeoutExpired("kubectl", 20), "timeout"),
                (FileNotFoundError(), "kubectl_missing")):
            with self.assertRaises(KubectlError) as ctx:
                run_kubectl(deploy_args("default"), kubeconfig="k",
                            runner=mock.Mock(side_effect=side_effect))
            self.assertEqual(ctx.exception.kind, kind)

    def test_error_message_capped(self):
        exc = subprocess.CalledProcessError(1, "kubectl", stderr="x" * 5000)
        with self.assertRaises(KubectlError) as ctx:
            run_kubectl(deploy_args("default"), kubeconfig="k",
                        runner=mock.Mock(side_effect=exc))
        self.assertEqual(len(ctx.exception.message), 500)


def crashing_pods_text():
    raw = json.loads((FIXTURES / "prod" / "pods.json").read_text())
    status = raw["items"][0]["status"]["containerStatuses"][0]
    status["state"] = {"waiting": {"reason": "CrashLoopBackOff"}}
    status["ready"] = False
    return json.dumps(raw)


class ClusterStateTests(unittest.TestCase):
    def test_prod_is_healthy(self):
        r, _ = prod()
        self.assertEqual(r["cluster_state"]["state"], "healthy",
                         r["cluster_state"]["reasons"])

    def test_demo_old_restart_is_healthy(self):
        fake = FakeKubectl("demo", "client-demo",
                           "app=receptionist-demo,client=demo")
        r = collect_target(TARGETS["demo"], kubectl=fake, clock=Clock())
        self.assertEqual(r["cluster_state"]["state"], "healthy",
                         r["cluster_state"]["reasons"])

    def test_window_comes_from_target_config(self):
        # Demo's restart is about 15 days old. A 23-day window makes it recent.
        config = dataclasses.replace(TARGETS["demo"],
                                     restart_settle_seconds=2_000_000)
        fake = FakeKubectl("demo", "client-demo",
                           "app=receptionist-demo,client=demo")
        r = collect_target(config, kubectl=fake, clock=Clock())
        self.assertEqual(r["cluster_state"]["state"], "degraded")
        self.assertIn("last_termination", " ".join(r["cluster_state"]["reasons"]))

    def test_crash_loop_is_down(self):
        r, _ = prod({tuple(pods_args("default", "app=receptionist")):
                     crashing_pods_text()})
        self.assertEqual(r["cluster_state"]["state"], "down")

    def test_deployment_failure_is_unknown(self):
        r, _ = prod({tuple(deploy_args("default")):
                     KubectlError("kubectl_error", "Forbidden")})
        self.assertEqual(r["cluster_state"],
                         {"state": "unknown",
                          "reasons": ["deployment was not collected",
                                      "pods was not collected"]})

    def test_logs_failure_does_not_change_the_grade(self):
        r, _ = prod({tuple(logs_args("default")):
                     KubectlError("timeout", "slow")})
        self.assertEqual(r["cluster_state"]["state"], "healthy")
        self.assertEqual([e["source"] for e in r["errors"]], ["logs"])


def doc(*targets):
    """A run document from (state, error_sources) pairs."""
    return {"results": [
        {"cluster_state": {"state": state, "reasons": ["x"]},
         "errors": [{"source": s, "type": "timeout", "message": "m"}
                    for s in sources]}
        for state, sources in targets]}


class ExitCodeTests(unittest.TestCase):
    def test_all_healthy_and_collected(self):
        self.assertEqual(live_collector.exit_code(
            doc(("healthy", []), ("healthy", []))), 0)

    def test_down_or_degraded_pages(self):
        for state in ("down", "degraded"):
            self.assertEqual(live_collector.exit_code(
                doc(("healthy", []), (state, []))), 1, state)

    def test_unknown_means_look_at_the_tool(self):
        self.assertEqual(live_collector.exit_code(doc(("unknown", []))), 2)

    def test_a_logs_failure_alone_is_2(self):
        self.assertEqual(live_collector.exit_code(
            doc(("healthy", ["logs"]))), 2)

    def test_a_real_finding_wins_over_a_collection_problem(self):
        self.assertEqual(live_collector.exit_code(
            doc(("down", []), ("healthy", ["logs"]))), 1)
        self.assertEqual(live_collector.exit_code(
            doc(("unknown", ["deployment", "pods"]), ("degraded", []))), 1)

    def test_main_returns_the_exit_code(self):
        import os, tempfile
        from unittest import mock
        with tempfile.NamedTemporaryFile() as kubeconfig:
            env = {"TRIAGE_KUBECONFIG": kubeconfig.name}
            for document, expected in ((doc(("healthy", [])), 0),
                                       (doc(("down", [])), 1),
                                       (doc(("unknown", [])), 2)):
                with mock.patch.dict(os.environ, env, clear=True), \
                        mock.patch.object(live_collector, "run",
                                          return_value=document), \
                        redirect_stdout(io.StringIO()):
                    self.assertEqual(live_collector.main([]), expected)


class MainTests(unittest.TestCase):
    def test_refuses_without_kubeconfig_env(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(live_collector, "run") as run, \
                redirect_stderr(io.StringIO()):
            self.assertEqual(live_collector.main([]), 2)
        run.assert_not_called()

    def test_refuses_missing_file(self):
        env = {"TRIAGE_KUBECONFIG": "/nonexistent/triage"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(live_collector, "run") as run, \
                redirect_stderr(io.StringIO()):
            self.assertEqual(live_collector.main([]), 2)
        run.assert_not_called()

    def test_unknown_host_rejected(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            live_collector.main(["--target", "evil.example"])

    def test_old_host_flag_is_gone(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            live_collector.main(["--host", "cananswer.ca"])


if __name__ == "__main__":
    unittest.main()
