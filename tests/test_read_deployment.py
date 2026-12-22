"""Unit 2b tests: read_deployment. Committed fixtures and hand-made cases."""
import copy
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from k8s_reader import read_deployment  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = "2026-12-16T16:00:00Z"
KEYS = {"collected_at", "container_name", "name", "namespace",
        "desired_image", "revision",
        "generation", "observed_generation", "replicas_wanted",
        "replicas_current", "replicas_updated", "replicas_ready",
        "replicas_available", "replicas_unavailable", "selector",
        "conditions"}


def load(env):
    return json.loads((FIXTURES / env / "deployment.json").read_text())


def run(deployment, container_name="receptionist"):
    return read_deployment(deployment, collected_at=NOW,
                           container_name=container_name)


class ReadDeploymentFixtureTests(unittest.TestCase):
    def test_prod_fixture(self):
        self.assertEqual(run(load("prod")), {
            "collected_at": NOW,
            "container_name": "receptionist",
            "name": "receptionist",
            "namespace": "ns-prod",
            "desired_image": "ghcr.io/cheonu/smb-ai-receptionist:a5cc93b",
            "revision": 80,
            "generation": 155,
            "observed_generation": 155,
            "replicas_wanted": 1,
            "replicas_current": 1,
            "replicas_updated": 1,
            "replicas_ready": 1,
            "replicas_available": 1,
            "replicas_unavailable": 0,
            "selector": {"app": "receptionist"},
            "conditions": [
                {"type": "Available", "status": "True",
                 "reason": "MinimumReplicasAvailable",
                 "message": "Deployment has minimum availability."},
                {"type": "Progressing", "status": "True",
                 "reason": "NewReplicaSetAvailable",
                 "message": "ReplicaSet \"receptionist-5c8d7f9b4d\" has "
                            "successfully progressed."},
            ],
        })

    def test_demo_fixture(self):
        r = run(load("demo"))
        self.assertEqual(r["namespace"], "ns-demo")
        self.assertEqual(r["revision"], 34)
        self.assertEqual(r["selector"],
                         {"app": "receptionist-demo", "client": "demo"})
        self.assertEqual(r["desired_image"],
                         "ghcr.io/cheonu/smb-ai-receptionist:6ce81d8")

    def test_demo_conditions_are_sorted(self):
        # The demo fixture lists Progressing before Available.
        raw = [c["type"] for c in load("demo")["status"]["conditions"]]
        self.assertEqual(raw, ["Progressing", "Available"])
        self.assertEqual([c["type"] for c in run(load("demo"))["conditions"]],
                         ["Available", "Progressing"])


class ReadDeploymentEvidenceTests(unittest.TestCase):
    """Missing fields are evidence: never raise, same keys every time."""

    def setUp(self):
        self.d = copy.deepcopy(load("prod"))

    def test_omitted_counts_are_zero(self):
        for key in ("readyReplicas", "availableReplicas", "updatedReplicas",
                    "replicas"):
            del self.d["status"][key]
        r = run(self.d)
        self.assertEqual((r["replicas_current"], r["replicas_ready"],
                          r["replicas_available"], r["replicas_updated"]),
                         (0, 0, 0, 0))

    def test_missing_spec_replicas_is_unknown_not_zero(self):
        del self.d["spec"]["replicas"]
        self.assertIsNone(run(self.d)["replicas_wanted"])

    def test_missing_status_entirely(self):
        del self.d["status"]
        r = run(self.d)
        self.assertEqual(set(r), KEYS)
        self.assertEqual((r["replicas_ready"], r["conditions"],
                          r["observed_generation"]), (0, [], None))

    def test_revision_is_an_int(self):
        self.d["metadata"]["annotations"][
            "deployment.kubernetes.io/revision"] = "9"
        nine = run(self.d)["revision"]
        self.d["metadata"]["annotations"][
            "deployment.kubernetes.io/revision"] = "10"
        ten = run(self.d)["revision"]
        self.assertLess(nine, ten)  # "9" > "10" as strings

    def test_revision_missing_or_garbage_is_none(self):
        self.d["metadata"]["annotations"][
            "deployment.kubernetes.io/revision"] = "abc"
        self.assertIsNone(run(self.d)["revision"])
        del self.d["metadata"]["annotations"]
        self.assertIsNone(run(self.d)["revision"])

    def test_container_matched_by_name_not_position(self):
        self.d["spec"]["template"]["spec"]["containers"].insert(
            0, {"name": "sidecar", "image": "busybox:1"})
        self.assertEqual(run(self.d)["desired_image"],
                         "ghcr.io/cheonu/smb-ai-receptionist:a5cc93b")

    def test_no_receptionist_container_is_none(self):
        self.d["spec"]["template"]["spec"]["containers"] = [
            {"name": "sidecar", "image": "busybox:1"}]
        r = run(self.d)
        self.assertIsNone(r["desired_image"])
        self.assertNotIn("busybox", json.dumps(r))

    def test_progress_deadline_exceeded_is_kept(self):
        self.d["status"]["conditions"][1].update(
            status="False", reason="ProgressDeadlineExceeded",
            message="ReplicaSet has timed out progressing.")
        progressing = [c for c in run(self.d)["conditions"]
                       if c["type"] == "Progressing"][0]
        self.assertEqual((progressing["status"], progressing["reason"]),
                         ("False", "ProgressDeadlineExceeded"))

    def test_conditions_keep_four_keys_sorted_by_type(self):
        r = run(self.d)
        self.assertEqual([c["type"] for c in r["conditions"]],
                         ["Available", "Progressing"])
        for c in r["conditions"]:
            self.assertEqual(set(c), {"type", "status", "reason", "message"})

    def test_condition_without_type_does_not_crash(self):
        self.d["status"]["conditions"].append({"status": "True"})
        types = [c["type"] for c in run(self.d)["conditions"]]
        self.assertEqual(types, [None, "Available", "Progressing"])

    def test_stale_status_is_reported_not_judged(self):
        self.d["metadata"]["generation"] = 156
        r = run(self.d)
        self.assertEqual((r["generation"], r["observed_generation"]),
                         (156, 155))

    def test_shape_and_json(self):
        r = run(self.d)
        self.assertEqual(set(r), KEYS)
        json.dumps(r)


class ReadDeploymentShapeTests(unittest.TestCase):
    """Wrong shape is a caller bug: raise, and never echo the input."""

    def test_not_a_dict(self):
        for bad in (None, [], "receptionist", 3):
            with self.assertRaises(ValueError):
                run(bad)

    def test_pod_list_raises(self):
        pods = json.loads((FIXTURES / "prod" / "pods.json").read_text())
        with self.assertRaises(ValueError):
            run(pods)

    def test_missing_kind_raises(self):
        d = load("prod")
        del d["kind"]
        with self.assertRaises(ValueError):
            run(d)

    def test_error_never_echoes_input(self):
        bad = {"kind": "List", "items": [{"env": "TWILIO_TOKEN=hunter2"}]}
        with self.assertRaises(ValueError) as ctx:
            run(bad)
        self.assertNotIn("hunter2", str(ctx.exception))
        self.assertIn("Deployment", str(ctx.exception))


class ContainerNameTests(unittest.TestCase):
    """The container comes from config and is passed in. Nothing guesses."""

    def setUp(self):
        self.d = copy.deepcopy(load("prod"))
        self.d["spec"]["template"]["spec"]["containers"] = [
            {"name": "sidecar", "image": "busybox:1"},
            {"name": "api", "image": "ghcr.io/example/api:abc1234"}]

    def test_api_container_beside_a_sidecar(self):
        r = run(self.d, container_name="api")
        self.assertEqual(r["container_name"], "api")
        self.assertEqual(r["desired_image"], "ghcr.io/example/api:abc1234")
        self.assertNotIn("busybox", json.dumps(r))

    def test_the_name_given_is_the_only_one_used(self):
        r = run(self.d, container_name="receptionist")
        self.assertEqual(r["container_name"], "receptionist")
        self.assertIsNone(r["desired_image"])
        self.assertNotIn("busybox", json.dumps(r))
        self.assertNotIn("example/api", json.dumps(r))

    def test_container_name_is_required(self):
        with self.assertRaises(TypeError):
            read_deployment(load("prod"), collected_at=NOW)

    def test_no_module_level_container_constant(self):
        import k8s_reader
        self.assertFalse(hasattr(k8s_reader, "CONTAINER_NAME"))


if __name__ == "__main__":
    unittest.main()
