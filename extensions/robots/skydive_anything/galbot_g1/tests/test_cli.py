"""Tests for the standalone entrypoint (no framework, no SDK).

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import http.client
import json
import sys
import threading
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from galbot_g1 import cli  # noqa: E402
from galbot_g1.driver import make_driver  # noqa: E402


class StatusCommandTest(unittest.TestCase):
    def test_status_prints_observation(self):
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["status", "--fake"])
        self.assertEqual(code, 0)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(len(payload["snapshot"]["joints_rad"]["left_arm"]), 7)
        self.assertIn("left_wrist", payload["snapshot"]["cameras"])

    def test_no_command_prints_help(self):
        buffer = StringIO()
        with redirect_stdout(buffer):
            code = cli.main([])
        self.assertEqual(code, 2)
        self.assertIn("status", buffer.getvalue())


class ServeCommandTest(unittest.TestCase):
    def setUp(self):
        self.driver = make_driver(fake=True, cameras=False)
        self.driver.connect()
        lock = threading.Lock()
        self.server = cli.Server(("127.0.0.1", 0), cli.make_handler(self.driver, lock))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.driver.close()

    def request(self, method, path, payload=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        body = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"} if body else {}
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = json.loads(response.read() or b"{}")
        connection.close()
        return response.status, data

    def test_state_and_health(self):
        status, data = self.request("GET", "/state")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["snapshot"]["joints_rad"]["head"]), 2)
        status, health = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ready"])

    def test_action_executes_and_stop(self):
        status, data = self.request(
            "POST",
            "/action",
            {"primitive": "joint", "group": "head", "index": 0, "delta": 0.05, "speed": 0.2},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "succeeded")
        self.assertIn("elapsed_s", data)
        status, stopped = self.request("POST", "/stop")
        self.assertEqual(status, 200)
        self.assertEqual(stopped["status"], "ok")

    def test_infeasible_action_is_rejected(self):
        status, data = self.request(
            "POST",
            "/action",
            {"primitive": "tool", "group": "left_arm", "axis": 0, "delta": 0.5, "speed": 0.001},
        )
        self.assertEqual(status, 400)
        # 越界由动作校验或行程预算拦下，两者都要求错误里说明「超」在哪。
        self.assertIn("超", data["error"])

    def test_unknown_route(self):
        status, _ = self.request("GET", "/nope")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
