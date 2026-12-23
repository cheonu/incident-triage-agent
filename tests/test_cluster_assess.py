"""Grading tests. Records come from the real readers run on fixtures."""
import copy
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cluster_assess import assess_cluster  # noqa: E402
from k8s_reader import read_deployment, read_pods  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = "2026-12-16T16:00:00Z"
WINDOW = 1800
STATES = {"healthy", "degraded", "down", "unknown"}
STALE = ("observed_generation is 155, generation is 156: Deployment status "
         "does not yet describe the current spec")


def load(env, kind):
    return json.loads((FIXTURES / env / f"{kind}.json").read_text())


def deployment(env="prod"):
    return read_deployment(load(env, "deployment"), collected_at=NOW,
                           container_name="receptionist")


def pods(env="prod"):
    return read_pods(load(env, "pods"), collected_at=NOW,
                     container_name="receptionist")


def grade(d, p, window=WINDOW):
    return assess_cluster(d, p, restart_settle_seconds=window)


def text(result):
    return " | ".join(result["reasons"])


class Base(unittest.TestCase):
    def setUp(self):
        self.d = deployment()
        self.p = pods()
        self.pod = self.p["pods"][0]

    def assertState(self, state, *phrases):
        result = grade(self.d, self.p)
        self.assertEqual(result["state"], state, result["reasons"])
        for phrase in phrases:
            self.assertIn(phrase, text(result))
        return result

    def add_pod(self, name, **changes):
        extra = copy.deepcopy(self.pod)
        extra.update(name=name, **changes)
        self.p["pods"].append(extra)
        self.p["pod_count"] = len(self.p["pods"])
        return extra


class FixtureTests(Base):
    def test_prod_is_healthy(self):
        result = self.assertState("healthy", "1 of 1")

    def test_demo_old_restart_is_healthy(self):
        # Demo restarted on 2026-12-01, about 15 days before NOW.
        result = grade(deployment("demo"), pods("demo"))
        self.assertEqual(result["state"], "healthy", result["reasons"])


class NotCollectedTests(Base):
    def test_deployment_missing(self):
        result = grade(None, self.p)
        self.assertEqual(result["state"], "unknown")
        self.assertIn("deployment", text(result))

    def test_pods_missing(self):
        result = grade(self.d, None)
        self.assertEqual(result["state"], "unknown")
        self.assertIn("pods", text(result))

    def test_both_missing_names_both(self):
        result = grade(None, None)
        self.assertEqual(result["state"], "unknown")
        self.assertIn("deployment", text(result))
        self.assertIn("pods", text(result))

    def test_not_collected_is_never_down(self):
        self.pod["waiting_reason"] = "CrashLoopBackOff"
        self.assertEqual(grade(None, self.p)["state"], "unknown")


class ReplicasWantedTests(Base):
    def test_scaled_to_zero_is_unknown_not_down(self):
        self.d["replicas_wanted"] = 0
        self.p["pods"], self.p["pod_count"] = [], 0
        result = self.assertState("unknown")
        self.assertEqual(result["reasons"], ["replicas_wanted is 0"])

    def test_wanted_unknown_is_unknown(self):
        self.d["replicas_wanted"] = None
        self.assertState("unknown", "replicas_wanted")


class StaleGenerationTests(Base):
    def setUp(self):
        super().setUp()
        self.d["generation"] = 156

    def test_alone_caps_at_degraded(self):
        result = self.assertState("degraded")
        self.assertEqual(result["reasons"], [STALE])

    def test_does_not_hide_a_crash_loop(self):
        self.pod.update(waiting_reason="CrashLoopBackOff", state="waiting",
                        container_ready=False)
        result = self.assertState("down", "CrashLoopBackOff")
        self.assertIn(STALE, result["reasons"])

    def test_degraded_keeps_both_reasons(self):
        self.pod["container_ready"] = False
        result = self.assertState("degraded", "container_ready")
        self.assertIn(STALE, result["reasons"])

    def test_missing_generation_is_not_stale(self):
        self.d["generation"] = None
        self.assertState("healthy")


class DownTests(Base):
    def test_progress_deadline_exceeded(self):
        for c in self.d["conditions"]:
            if c["type"] == "Progressing":
                c.update(status="False", reason="ProgressDeadlineExceeded")
        self.assertState("down", "ProgressDeadlineExceeded")

    def test_no_pod_matched(self):
        self.p["pods"], self.p["pod_count"] = [], 0
        self.assertState("down", "pod_count is 0")

    def test_bad_waiting_reasons(self):
        for reason in ("CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull"):
            self.setUp()
            self.pod.update(waiting_reason=reason, state="waiting",
                            container_ready=False)
            result = self.assertState("down", reason, "receptionist-")

    def test_terminated_now(self):
        self.pod.update(state="terminated", container_ready=False)
        self.assertState("down", "terminated")

    def test_down_lists_only_the_down_evidence(self):
        self.pod.update(waiting_reason="CrashLoopBackOff", state="waiting",
                        container_ready=False)
        result = grade(self.d, self.p)
        self.assertNotIn("container_ready", text(result))


class MultiReplicaTests(Base):
    def test_one_broken_beside_a_ready_one_is_degraded(self):
        self.d["replicas_wanted"] = 2
        self.add_pod("receptionist-5c8d7f9b4d-bad01",
                     waiting_reason="CrashLoopBackOff", state="waiting",
                     container_ready=False)
        result = self.assertState("degraded", "CrashLoopBackOff",
                                  "receptionist-5c8d7f9b4d-bad01")

    def test_all_broken_is_down(self):
        self.d["replicas_wanted"] = 2
        self.pod.update(waiting_reason="CrashLoopBackOff", state="waiting",
                        container_ready=False)
        self.add_pod("receptionist-5c8d7f9b4d-bad01",
                     waiting_reason="ImagePullBackOff", state="waiting",
                     container_ready=False)
        self.assertState("down", "CrashLoopBackOff", "ImagePullBackOff")

    def test_fewer_ready_than_wanted(self):
        self.d["replicas_wanted"] = 2
        self.assertState("degraded", "1 of 2")


class DegradedTests(Base):
    def test_not_ready(self):
        self.pod["container_ready"] = False
        self.assertState("degraded", "container_ready")

    def test_main_container_absent(self):
        for key in ("container_ready", "running_image", "state",
                    "waiting_reason", "last_termination"):
            self.pod[key] = None
        self.assertState("degraded", "container_ready")

    def test_terminating(self):
        self.pod["deletion_timestamp"] = "2026-12-16T15:59:00Z"
        self.assertState("degraded", "deletion_timestamp")

    def test_image_mismatch_names_both(self):
        self.pod["running_image"] = "ghcr.io/cheonu/smb-ai-receptionist:0ld0ld0"
        self.assertState("degraded", "0ld0ld0", "a5cc93b")

    def test_every_degraded_reason_is_listed(self):
        self.pod["container_ready"] = False
        self.pod["deletion_timestamp"] = "2026-12-16T15:59:00Z"
        self.pod["running_image"] = "ghcr.io/cheonu/smb-ai-receptionist:0ld0ld0"
        result = self.assertState("degraded", "container_ready",
                                  "deletion_timestamp", "0ld0ld0")


class RecentRestartTests(Base):
    def restart(self, finished_at):
        self.pod["restart_count"] = 1
        self.pod["last_termination"] = {
            "reason": "Error", "exit_code": 1,
            "started_at": "2026-12-16T10:00:00Z", "finished_at": finished_at}

    def test_ten_minutes_ago(self):
        self.restart("2026-12-16T15:50:00Z")
        self.assertState("degraded", "last_termination", "600")

    def test_just_inside_the_window(self):
        self.restart("2026-12-16T15:30:01Z")
        self.assertState("degraded")

    def test_exactly_at_the_window_is_settled(self):
        self.restart("2026-12-16T15:30:00Z")
        self.assertState("healthy")

    def test_older_is_settled(self):
        self.restart("2026-12-16T15:29:00Z")
        self.assertState("healthy")

    def test_window_comes_from_the_caller(self):
        self.restart("2026-12-16T15:50:00Z")
        self.assertEqual(grade(self.d, self.p, window=300)["state"], "healthy")
        self.assertEqual(grade(self.d, self.p, window=3600)["state"], "degraded")

    def test_future_finish_is_clock_skew(self):
        self.restart("2026-12-16T16:02:00Z")
        result = self.assertState("degraded", "clock skew", "120")
        self.assertNotIn("-120", text(result))

    def test_missing_times_do_not_fire(self):
        self.restart(None)
        self.assertState("healthy")
        self.restart("2026-12-16T15:50:00Z")
        self.p["collected_at"] = None
        self.assertState("healthy")

    def test_window_is_required(self):
        with self.assertRaises(TypeError):
            assess_cluster(self.d, self.p)


class ShapeTests(Base):
    def test_shape_and_json(self):
        cases = [(self.d, self.p), (None, self.p), (self.d, None)]
        for d, p in cases:
            result = grade(d, p)
            self.assertEqual(set(result), {"state", "reasons"})
            self.assertIn(result["state"], STATES)
            self.assertTrue(result["reasons"])
            self.assertTrue(all(isinstance(r, str) and r for r in result["reasons"]))
            json.dumps(result)

    def test_does_not_mutate_inputs(self):
        self.pod.update(waiting_reason="CrashLoopBackOff", state="waiting",
                        container_ready=False)
        before = (copy.deepcopy(self.d), copy.deepcopy(self.p))
        grade(self.d, self.p)
        self.assertEqual((self.d, self.p), before)


if __name__ == "__main__":
    unittest.main()
