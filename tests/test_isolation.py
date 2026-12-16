"""V11.14.0 O7：普通单测默认隔离真实网络、CPA 凭据与真实 HOME。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

_TEST_DIR = os.path.dirname(os.path.abspath(__file__))
if _TEST_DIR not in sys.path:
    sys.path.insert(0, _TEST_DIR)
import _isolation_guard as _isolation  # noqa: E402
_isolation.activate()

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
sys.path.insert(0, SCRIPTS)
import sol_call as SC  # noqa: E402


class _NetworkReached(Exception):
    pass


class IsolationGuardTests(unittest.TestCase):
    def test_environment_is_isolated_before_project_imports(self):
        self.assertEqual(os.environ.get("COPILOT_SOL_TEST_ISOLATION"), "1")
        self.assertNotIn("COPILOT_SOL_ALLOW_REAL_NETWORK", os.environ)
        self.assertNotIn("COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP", os.environ)
        for name in ("CUSTOM_127_API_KEY", "OPENAI_API_KEY",
                     "COPILOT_SOL_API_KEY", "COPILOT_COGNITION_API_KEY"):
            self.assertNotIn(name, os.environ)
        isolated_home = os.environ.get("COPILOT_TEST_ISOLATED_HOME", "")
        self.assertTrue(isolated_home)
        self.assertEqual(os.environ.get("HOME"), isolated_home)
        self.assertTrue(os.path.isdir(isolated_home))

    def test_no_real_credentials_are_required_or_available(self):
        with self.assertRaises(SC.CognitionError):
            SC.resolve_api_key()

    def test_unmocked_post_fails_before_network_layer(self):
        original = SC._network

        def forbidden():
            raise AssertionError("测试隔离下不得进入网络层")

        SC._network = forbidden
        try:
            with self.assertRaises(SC.CognitionUpstreamError) as ctx:
                SC._post_once("http://127.0.0.1:8317/v1/responses",
                              "test-key", {}, 5)
            self.assertEqual(ctx.exception.code,
                             "cognition_test_network_blocked")
            with self.assertRaises(SC.CognitionUpstreamError) as ctx:
                SC._post_once("https://example.com/v1/responses",
                              "test-key", {}, 5)
            self.assertEqual(ctx.exception.code,
                             "cognition_test_network_blocked")
        finally:
            SC._network = original

    def test_local_http_allowlist_excludes_cpa_port(self):
        original = SC._network

        def reached():
            raise _NetworkReached()

        SC._network = reached
        try:
            with _isolation.allow_local_test_http():
                with self.assertRaises(SC.CognitionUpstreamError) as ctx:
                    SC._post_once("http://127.0.0.1:8317/v1/responses",
                                  "test-key", {}, 5)
                self.assertEqual(ctx.exception.code,
                                 "cognition_test_network_blocked")
                with self.assertRaises(SC.CognitionUpstreamError):
                    SC._post_once("https://example.com/v1/responses",
                                  "test-key", {}, 5)
                with self.assertRaises(_NetworkReached):
                    SC._post_once("http://127.0.0.1:9/v1/responses",
                                  "test-key", {}, 5)
        finally:
            SC._network = original
            self.assertNotIn("COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP", os.environ)

    def test_real_network_requires_explicit_flag(self):
        original = SC._network
        previous = os.environ.get("COPILOT_SOL_ALLOW_REAL_NETWORK")
        os.environ["COPILOT_SOL_ALLOW_REAL_NETWORK"] = "1"

        def reached():
            raise _NetworkReached()

        SC._network = reached
        try:
            with self.assertRaises(_NetworkReached):
                SC._post_once("http://127.0.0.1:8317/v1/responses",
                              "test-key", {}, 5)
        finally:
            SC._network = original
            if previous is None:
                os.environ.pop("COPILOT_SOL_ALLOW_REAL_NETWORK", None)
            else:
                os.environ["COPILOT_SOL_ALLOW_REAL_NETWORK"] = previous

    def test_child_activation_isolates_home_and_strips_credentials(self):
        code = (
            "import json, os, sys\n"
            "sys.path.insert(0, 'tests')\n"
            "import _isolation_guard as g\n"
            "before = os.environ.get('HOME')\n"
            "g.activate()\n"
            "print(json.dumps({\n"
            "  'flag': os.environ.get('COPILOT_SOL_TEST_ISOLATION'),\n"
            "  'cred_removed': 'CUSTOM_127_API_KEY' not in os.environ,\n"
            "  'real_flag_removed': 'COPILOT_SOL_ALLOW_REAL_NETWORK' not in os.environ,\n"
            "  'local_flag_removed': 'COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP' not in os.environ,\n"
            "  'home_changed': os.environ.get('HOME') != before,\n"
            "  'xdg_set': bool(os.environ.get('XDG_STATE_HOME')),\n"
            "}))\n"
        )
        env = dict(os.environ)
        env.update({
            "HOME": "/tmp/copilot-test-fake-home",
            "CUSTOM_127_API_KEY": "dummy-non-secret-placeholder",
            "COPILOT_SOL_ALLOW_REAL_NETWORK": "1",
            "COPILOT_SOL_ALLOW_LOCAL_TEST_HTTP": "1",
            "COPILOT_SOL_TEST_ISOLATION": "0",
        })
        for name in ("COPILOT_TEST_ISOLATED_HOME",
                     "COPILOT_SOL_TEST_ISOLATION"):
            env.pop(name, None)
        proc = subprocess.run([sys.executable, "-B", "-c", code],
                              cwd=ROOT, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8"))
        facts = json.loads(proc.stdout.decode("utf-8"))
        self.assertEqual(facts["flag"], "1")
        self.assertTrue(facts["cred_removed"])
        self.assertTrue(facts["real_flag_removed"])
        self.assertTrue(facts["local_flag_removed"])
        self.assertTrue(facts["home_changed"])
        self.assertTrue(facts["xdg_set"])


if __name__ == "__main__":
    unittest.main()
