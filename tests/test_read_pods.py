"""Unit 2b tests: age_seconds and read_pods. Committed fixtures plus edits."""
import copy
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from k8s_reader import age_seconds, read_pods  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
NOW = "2026-12-16T16:00:00Z"
POD_KEYS = {"name", "namespace", "phase", "deletion_timestamp",
            "pod_started_at", "pod_age_seconds", "container_ready",
            "running_image", "image_id", "restart_count", "state",
            "waiting_reason", "container_started_at",
            "container_age_seconds", "current_termination",
            "last_termination"}
CONTAINER_KEYS = POD_KEYS - {"name", "namespace", "phase",
                             "deletion_timestamp", "pod_started_at",
                             "pod_age_seconds"}


def load(env):
    return json.loads((FIXTURES / env / "pods.json").read_text())


def run(pods, container_name="receptionist"):
    return read_pods(pods, collected_at=NOW, container_name=container_name)


def status_of(pods):
    return pods["items"][0]["status"]["containerStatuses"][0]


class AgeSecondsTests(unittest.TestCase):
    def test_normal(self):
        self.assertEqual(age_seconds("2026-12-16T15:59:00Z", NOW), 60.0)

    def test_negative_is_kept(self):
        self.assertEqual(age_seconds("2026-12-16T16:00:30Z", NOW), -30.0)

    def test_missing_is_none(self):
        self.assertIsNone(age_seconds(None, NOW))
        self.assertIsNone(age_seconds("2026-12-16T15:59:00Z", None))

    def test_not_utc_is_none(self):
        # restartedAt in the real Deployment uses -05:00. Never guess.
        self.assertIsNone(age_seconds("2026-11-16T00:08:14-05:00", NOW))
        self.assertIsNone(age_seconds("2026-12-16T15:59:00", NOW))

    def test_garbage_is_none(self):
        for bad in ("", "yesterday", "Z", 12345):
            self.assertIsNone(age_seconds(bad, NOW))


class ReadPodsFixtureTests(unittest.TestCase):
    def test_prod_fixture(self):
        self.assertEqual(run(load("prod")), {
            "collected_at": NOW,
            "container_name": "receptionist",
            "pod_count": 1,
            "pods": [{
                "name": "receptionist-5c8d7f9b4d-x7k2q",
                "namespace": "ns-prod",
                "phase": "Running",
                "deletion_timestamp": None,
                "pod_started_at": "2026-12-02T02:20:03Z",
                "pod_age_seconds": 1258797.0,
                "container_ready": True,
                "running_image": "ghcr.io/cheonu/smb-ai-receptionist:a5cc93b",
                "image_id": "sha256:" + "a" * 64,
                "restart_count": 0,
                "state": "running",
                "waiting_reason": None,
                "container_started_at": "2026-12-02T02:20:04Z",
                "container_age_seconds": 1258796.0,
                "current_termination": None,
                "last_termination": None,
            }],
        })

    def test_demo_restart_is_visible(self):
        pod = run(load("demo"))["pods"][0]
        self.assertEqual(pod["restart_count"], 1)
        self.assertEqual(pod["pod_age_seconds"], 1517702.0)
        self.assertEqual(pod["container_age_seconds"], 1342813.0)
        self.assertLess(pod["container_age_seconds"], pod["pod_age_seconds"])
        self.assertEqual(pod["last_termination"], {
            "reason": "Unknown", "exit_code": 255,
            "started_at": "2026-11-29T02:24:58Z",
            "finished_at": "2026-12-01T02:59:35Z"})


class ReadPodsEvidenceTests(unittest.TestCase):
    """Missing fields are evidence: never raise, same keys every time."""

    def setUp(self):
        self.p = copy.deepcopy(load("prod"))

    def test_zero_pods_is_a_stated_fact(self):
        self.assertEqual(run({"kind": "List", "items": []}),
                         {"collected_at": NOW, "container_name": "receptionist",
                          "pod_count": 0, "pods": []})

    def test_crashloop_waiting_reason(self):
        s = status_of(self.p)
        s["state"] = {"waiting": {"reason": "CrashLoopBackOff"}}
        s["ready"], s["restartCount"] = False, 12
        pod = run(self.p)["pods"][0]
        self.assertEqual((pod["state"], pod["waiting_reason"],
                          pod["container_ready"], pod["restart_count"]),
                         ("waiting", "CrashLoopBackOff", False, 12))
        self.assertIsNone(pod["container_started_at"])
        self.assertIsNone(pod["container_age_seconds"])

    def test_currently_terminated(self):
        status_of(self.p)["state"] = {"terminated": {
            "reason": "OOMKilled", "exitCode": 137,
            "startedAt": "2026-12-16T15:00:00Z",
            "finishedAt": "2026-12-16T15:59:00Z"}}
        pod = run(self.p)["pods"][0]
        self.assertEqual(pod["state"], "terminated")
        self.assertEqual(pod["current_termination"]["reason"], "OOMKilled")
        self.assertEqual(pod["current_termination"]["exit_code"], 137)

    def test_terminating_pod(self):
        self.p["items"][0]["metadata"]["deletionTimestamp"] = \
            "2026-12-16T15:59:50Z"
        pod = run(self.p)["pods"][0]
        self.assertEqual((pod["phase"], pod["deletion_timestamp"]),
                         ("Running", "2026-12-16T15:59:50Z"))

    def test_no_container_statuses(self):
        # A Pending pod has no containerStatuses yet.
        item = self.p["items"][0]
        del item["status"]["containerStatuses"]
        item["status"]["phase"] = "Pending"
        pod = run(self.p)["pods"][0]
        self.assertEqual(set(pod), POD_KEYS)
        for key in CONTAINER_KEYS:
            self.assertIsNone(pod[key], key)
        self.assertEqual(pod["phase"], "Pending")

    def test_container_matched_by_name_not_position(self):
        sidecar = {"name": "sidecar", "ready": False, "restartCount": 99,
                   "image": "busybox:1", "imageID": "sha256:" + "c" * 64}
        self.p["items"][0]["status"]["containerStatuses"].insert(0, sidecar)
        pod = run(self.p)["pods"][0]
        self.assertEqual(pod["restart_count"], 0)
        self.assertNotIn("busybox", json.dumps(pod))

    def test_only_other_container_gives_none(self):
        self.p["items"][0]["status"]["containerStatuses"] = [
            {"name": "sidecar", "ready": True, "restartCount": 3}]
        pod = run(self.p)["pods"][0]
        for key in CONTAINER_KEYS:
            self.assertIsNone(pod[key], key)

    def test_no_start_time_means_no_age(self):
        del self.p["items"][0]["status"]["startTime"]
        pod = run(self.p)["pods"][0]
        self.assertIsNone(pod["pod_started_at"])
        self.assertIsNone(pod["pod_age_seconds"])

    def test_clock_skew_negative_age_kept(self):
        self.p["items"][0]["status"]["startTime"] = "2026-12-16T16:00:10Z"
        self.assertEqual(run(self.p)["pods"][0]["pod_age_seconds"], -10.0)

    def test_two_pods_sorted_by_name(self):
        second = copy.deepcopy(self.p["items"][0])
        second["metadata"]["name"] = "receptionist-5c8d7f9b4d-aaaaa"
        self.p["items"].append(second)
        r = run(self.p)
        self.assertEqual(r["pod_count"], 2)
        self.assertEqual([p["name"] for p in r["pods"]],
                         ["receptionist-5c8d7f9b4d-aaaaa",
                          "receptionist-5c8d7f9b4d-x7k2q"])

    def test_empty_last_state_is_none(self):
        self.assertIsNone(run(self.p)["pods"][0]["last_termination"])

    def test_shape_and_json(self):
        r = run(load("demo"))
        self.assertEqual(set(r), {"collected_at", "container_name",
                                  "pod_count", "pods"})
        self.assertEqual(set(r["pods"][0]), POD_KEYS)
        json.dumps(r)


class ReadPodsShapeTests(unittest.TestCase):
    """Wrong shape is a caller bug: raise, never echo the input."""

    def test_not_a_dict(self):
        for bad in (None, [], "pods"):
            with self.assertRaises(ValueError):
                run(bad)

    def test_deployment_raises(self):
        dep = json.loads((FIXTURES / "prod" / "deployment.json").read_text())
        with self.assertRaises(ValueError):
            run(dep)

    def test_missing_or_bad_items_raises(self):
        for bad in ({"kind": "List"}, {"kind": "List", "items": {}}):
            with self.assertRaises(ValueError):
                run(bad)

    def test_item_not_a_pod_raises(self):
        for item in ("pod", {"kind": "Deployment"}):
            with self.assertRaises(ValueError):
                run({"kind": "List", "items": [item]})

    def test_error_never_echoes_input(self):
        bad = {"kind": "List", "items": [{"kind": "Secret",
                                          "data": "hunter2"}]}
        with self.assertRaises(ValueError) as ctx:
            run(bad)
        self.assertNotIn("hunter2", str(ctx.exception))


class ContainerNameTests(unittest.TestCase):
    """The container comes from config and is passed in. Nothing guesses."""

    def setUp(self):
        self.p = copy.deepcopy(load("prod"))
        self.p["items"][0]["status"]["containerStatuses"] = [
            {"name": "sidecar", "ready": False, "restartCount": 40,
             "image": "busybox:1", "imageID": "sha256:" + "c" * 64,
             "state": {"waiting": {"reason": "CrashLoopBackOff"}}},
            {"name": "api", "ready": True, "restartCount": 2,
             "image": "ghcr.io/example/api:abc1234",
             "imageID": "sha256:" + "d" * 64,
             "state": {"running": {"startedAt": "2026-12-16T15:00:00Z"}}}]

    def test_api_container_beside_a_sidecar(self):
        r = run(self.p, container_name="api")
        pod = r["pods"][0]
        self.assertEqual(r["container_name"], "api")
        self.assertEqual((pod["restart_count"], pod["container_ready"],
                          pod["state"], pod["running_image"]),
                         (2, True, "running", "ghcr.io/example/api:abc1234"))
        dumped = json.dumps(r)
        for sidecar_value in ("busybox", "CrashLoopBackOff", "c" * 64):
            self.assertNotIn(sidecar_value, dumped)

    def test_the_name_given_is_the_only_one_used(self):
        r = run(self.p, container_name="receptionist")
        pod = r["pods"][0]
        for key in CONTAINER_KEYS:
            self.assertIsNone(pod[key], key)
        self.assertNotIn("busybox", json.dumps(r))

    def test_container_name_is_required(self):
        with self.assertRaises(TypeError):
            read_pods(load("prod"), collected_at=NOW)


if __name__ == "__main__":
    unittest.main()
