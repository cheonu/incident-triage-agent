"""Target config tests. No cluster, no network."""
import dataclasses
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import live_collector  # noqa: E402
from collector import DEFAULT_TARGETS  # noqa: E402
from targets import TARGETS, TargetConfig  # noqa: E402

VALID = dict(identifier="api-prod", host="api.example.com",
             health_url="https://api.example.com/healthz",
             namespace="client-a", workload="api", container_name="api",
             restart_settle_seconds=600)
BAD_NAMES = ["", None, 7, "-x", "--token=abc", "Api", "has space", "a/b",
             "a" * 64, "name\n", "api_server", "-", "a.b", " api"]
GOOD_NAMES = ["api", "receptionist", "a", "my-app-2", "a" * 63, "9lives"]


def make(**overrides):
    return TargetConfig(**{**VALID, **overrides})


class TableTests(unittest.TestCase):
    def test_identifiers(self):
        self.assertEqual(sorted(TARGETS), ["demo", "production"])
        for key, config in TARGETS.items():
            self.assertEqual(key, config.identifier)

    def test_production_values(self):
        c = TARGETS["production"]
        self.assertEqual((c.host, c.namespace, c.workload, c.container_name),
                         ("cananswer.ca", "default", "receptionist",
                          "receptionist"))

    def test_demo_values(self):
        c = TARGETS["demo"]
        self.assertEqual((c.host, c.namespace, c.workload, c.container_name),
                         ("demo.cananswer.ca", "client-demo", "receptionist",
                          "receptionist"))

    def test_configs_are_immutable(self):
        for field in ("namespace", "workload", "container_name", "health_url"):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(TARGETS["production"], field, "other")


class ValidationTests(unittest.TestCase):
    def test_valid_names_are_accepted(self):
        for name in GOOD_NAMES:
            for field in ("namespace", "workload", "container_name"):
                make(**{field: name})

    def test_bad_names_are_rejected_for_each_field(self):
        for field in ("identifier", "namespace", "workload", "container_name"):
            for bad in BAD_NAMES:
                with self.assertRaises(ValueError, msg=f"{field}={bad!r}"):
                    make(**{field: bad})

    def test_error_names_the_field(self):
        with self.assertRaises(ValueError) as ctx:
            make(container_name="")
        self.assertIn("container_name", str(ctx.exception))

    def test_health_url_must_be_https(self):
        with self.assertRaises(ValueError):
            make(health_url="http://api.example.com/healthz")

    def test_health_url_host_must_match_host(self):
        with self.assertRaises(ValueError):
            make(health_url="https://other.example.com/healthz")

    def test_health_url_must_be_a_url(self):
        for bad in ("", None, "api.example.com/healthz", "https://"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                make(health_url=bad)

    def test_api_container_beside_a_sidecar_is_a_valid_config(self):
        # The container name is configuration. The readers decide which
        # container's data to use from this value alone.
        self.assertEqual(make(container_name="api").container_name, "api")


class RestartSettleTests(unittest.TestCase):
    def test_cananswer_uses_thirty_minutes(self):
        for config in TARGETS.values():
            self.assertEqual(config.restart_settle_seconds, 1800)

    def test_must_be_a_positive_whole_number(self):
        for bad in (0, -1, 1.5, "1800", None, True):
            with self.assertRaises(ValueError, msg=repr(bad)):
                make(restart_settle_seconds=bad)

    def test_is_required(self):
        values = {k: v for k, v in VALID.items() if k != "restart_settle_seconds"}
        with self.assertRaises(TypeError):
            TargetConfig(**values)


class DriftTests(unittest.TestCase):
    """Until live_collector reads this table, the two must agree."""

    def test_health_urls_match_unit_1(self):
        self.assertEqual(sorted(c.health_url for c in TARGETS.values()),
                         sorted(DEFAULT_TARGETS))

    def test_live_collector_uses_this_table(self):
        self.assertIs(live_collector.TARGETS, TARGETS)

    def test_no_two_targets_share_a_namespace_or_host(self):
        configs = list(TARGETS.values())
        self.assertEqual(len({c.namespace for c in configs}), len(configs))
        self.assertEqual(len({c.host for c in configs}), len(configs))


if __name__ == "__main__":
    unittest.main()
