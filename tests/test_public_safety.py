from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import server


class LoopbackBindTests(unittest.TestCase):
    def test_accepts_ipv4_loopback_addresses(self) -> None:
        self.assertTrue(server.is_loopback_bind_host("127.0.0.1"))
        self.assertTrue(server.is_loopback_bind_host("127.1.2.3"))
        self.assertTrue(server.is_loopback_bind_host("localhost"))

    def test_rejects_non_loopback_addresses_and_hostnames(self) -> None:
        for host in ("0.0.0.0", "192.168.1.10", "10.0.0.5", "example.com", "::1"):
            with self.subTest(host=host):
                self.assertFalse(server.is_loopback_bind_host(host))


class PublicDefaultsTests(unittest.TestCase):
    def test_defaults_do_not_enable_remote_hosts(self) -> None:
        self.assertEqual(server.DEFAULT_CONFIG["spark"]["hosts"], [])
        self.assertEqual(server.DEFAULT_CONFIG["headnode"]["host"], "")

    def test_default_server_is_loopback_only(self) -> None:
        host = str(server.DEFAULT_CONFIG["server"]["host"])
        self.assertTrue(server.is_loopback_bind_host(host))

    def test_github_success_cache_is_ten_minutes(self) -> None:
        self.assertEqual(server.GITHUB_CACHE_SECONDS, 600)

    def test_github_commit_query_uses_authenticated_committer(self) -> None:
        self.assertEqual(
            server._github_commit_search_query("TrickRiggin", "2026-08-02"),
            "committer:TrickRiggin committer-date:>=2026-08-02",
        )


class HttpSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.DashboardHandler)
        cls.httpd.config = server.DEFAULT_CONFIG  # type: ignore[attr-defined]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=2)

    def test_serves_dashboard_and_public_config(self) -> None:
        with urllib.request.urlopen(f"{self.base_url}/", timeout=2) as response:
            self.assertIn(b"XENEON Dashboard", response.read())
        with urllib.request.urlopen(f"{self.base_url}/api/config", timeout=2) as response:
            payload = json.load(response)
        self.assertEqual(payload["location"]["name"], "San Francisco")

    def test_retired_agents_api_is_not_exposed(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"{self.base_url}/api/agents", timeout=2)
        self.assertEqual(caught.exception.code, 404)

    def test_retired_todo_api_is_not_exposed(self) -> None:
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"{self.base_url}/api/todos", timeout=2)
        self.assertEqual(caught.exception.code, 404)


if __name__ == "__main__":
    unittest.main()
