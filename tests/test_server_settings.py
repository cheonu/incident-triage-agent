"""Startup settings tests. Real temp files, a fake kubectl lookup."""
import functools
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from live_collector import run_kubectl  # noqa: E402
from server_settings import (ServerSettings, StartupError,  # noqa: E402
                             settings_from_env)


def found(name):
    return f"/usr/local/bin/{name}"


def not_found(name):
    return None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.kubeconfig = self.dir / "config-triage-reader"
        self.kubeconfig.write_text("apiVersion: v1\n# token: NOT-FOR-OUTPUT\n")

    def tearDown(self):
        os.chmod(self.kubeconfig, stat.S_IRUSR | stat.S_IWUSR)
        self.tmp.cleanup()

    def settings(self, environ, which=found):
        return settings_from_env(environ, which=which)


class NoKubeconfigTests(Base):
    def test_unset_is_partial_mode(self):
        s = self.settings({})
        self.assertIsInstance(s, ServerSettings)
        self.assertIsNone(s.kubectl)
        self.assertFalse(s.enable_logs)
        self.assertEqual(len(s.notes), 1)
        self.assertIn("TRIAGE_KUBECONFIG", s.notes[0])
        self.assertIn("disabled", s.notes[0])

    def test_never_falls_back_to_other_kubeconfigs(self):
        environ = {"KUBECONFIG": str(self.kubeconfig),
                   "HOME": str(self.dir)}
        (self.dir / ".kube").mkdir()
        (self.dir / ".kube" / "config").write_text("apiVersion: v1\n")
        self.assertIsNone(self.settings(environ).kubectl)

    def test_kubectl_is_not_looked_up_without_a_request(self):
        lookups = []
        self.settings({}, which=lambda name: lookups.append(name))
        self.assertEqual(lookups, [])

    def test_reads_only_the_mapping_it_is_given(self):
        real = {"TRIAGE_KUBECONFIG": str(self.kubeconfig),
                "TRIAGE_ENABLE_LOGS": "1"}
        with mock.patch.dict(os.environ, real):
            s = self.settings({})
        self.assertIsNone(s.kubectl)
        self.assertFalse(s.enable_logs)


class BrokenKubeconfigTests(Base):
    def assert_startup_error(self, environ, which=found, mentions="TRIAGE_KUBECONFIG"):
        with self.assertRaises(StartupError) as ctx:
            self.settings(environ, which=which)
        message = str(ctx.exception)
        self.assertIn(mentions, message)
        self.assertNotIn("NOT-FOR-OUTPUT", message)
        return message

    def test_empty_value(self):
        self.assert_startup_error({"TRIAGE_KUBECONFIG": ""})

    def test_missing_file(self):
        self.assert_startup_error(
            {"TRIAGE_KUBECONFIG": str(self.dir / "nope")})

    def test_a_directory_is_not_a_file(self):
        self.assert_startup_error({"TRIAGE_KUBECONFIG": str(self.dir)})

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root can read any file")
    def test_unreadable_file(self):
        os.chmod(self.kubeconfig, 0)
        self.assert_startup_error({"TRIAGE_KUBECONFIG": str(self.kubeconfig)})

    def test_kubectl_not_installed(self):
        self.assert_startup_error({"TRIAGE_KUBECONFIG": str(self.kubeconfig)},
                                  which=not_found, mentions="kubectl")

    def test_logs_flag_does_not_rescue_a_broken_config(self):
        self.assert_startup_error({"TRIAGE_KUBECONFIG": str(self.dir / "nope"),
                                   "TRIAGE_ENABLE_LOGS": "1"})


class RunnerTests(Base):
    def test_runner_uses_the_triage_kubeconfig_only(self):
        s = self.settings({"TRIAGE_KUBECONFIG": str(self.kubeconfig),
                           "KUBECONFIG": "/elsewhere/admin"})
        self.assertIsInstance(s.kubectl, functools.partial)
        self.assertIs(s.kubectl.func, run_kubectl)
        self.assertEqual(s.kubectl.keywords["kubeconfig"], str(self.kubeconfig))
        self.assertEqual(s.kubectl.keywords["timeout"], 20.0)
        self.assertEqual(s.notes, ())

    def test_cluster_without_logs_flag(self):
        s = self.settings({"TRIAGE_KUBECONFIG": str(self.kubeconfig)})
        self.assertIsNotNone(s.kubectl)
        self.assertFalse(s.enable_logs)


class LogsSwitchTests(Base):
    def test_exactly_one_enables_logs(self):
        s = self.settings({"TRIAGE_KUBECONFIG": str(self.kubeconfig),
                           "TRIAGE_ENABLE_LOGS": "1"})
        self.assertTrue(s.enable_logs)

    def test_other_values_do_not(self):
        for value in ("true", "yes", "TRUE", "on", " 1", "1 ", "01", "0",
                      "2", "1\n"):
            s = self.settings({"TRIAGE_KUBECONFIG": str(self.kubeconfig),
                               "TRIAGE_ENABLE_LOGS": value})
            self.assertFalse(s.enable_logs, repr(value))
            self.assertTrue(any("TRIAGE_ENABLE_LOGS" in n for n in s.notes),
                            f"no note for {value!r}")

    def test_empty_value_is_off_without_a_note(self):
        s = self.settings({"TRIAGE_KUBECONFIG": str(self.kubeconfig),
                           "TRIAGE_ENABLE_LOGS": ""})
        self.assertFalse(s.enable_logs)
        self.assertEqual(s.notes, ())

    def test_logs_requested_without_cluster_access(self):
        s = self.settings({"TRIAGE_ENABLE_LOGS": "1"})
        self.assertIsNone(s.kubectl)
        self.assertFalse(s.enable_logs)
        joined = " ".join(s.notes)
        self.assertIn("TRIAGE_ENABLE_LOGS", joined)
        self.assertIn("TRIAGE_KUBECONFIG", joined)

    def test_logs_never_on_without_a_runner(self):
        for kube in (None, str(self.kubeconfig)):
            for logs in (None, "", "1", "true"):
                environ = {}
                if kube is not None:
                    environ["TRIAGE_KUBECONFIG"] = kube
                if logs is not None:
                    environ["TRIAGE_ENABLE_LOGS"] = logs
                s = self.settings(environ)
                if s.enable_logs:
                    self.assertIsNotNone(s.kubectl, environ)


class ShapeTests(unittest.TestCase):
    def test_settings_are_immutable(self):
        s = settings_from_env({})
        with self.assertRaises(Exception):
            s.enable_logs = True


if __name__ == "__main__":
    unittest.main()
