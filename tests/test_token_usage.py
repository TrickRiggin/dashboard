from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import unittest
import urllib.request
from datetime import date
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import server


def make_cache_payload(buckets: list[dict[str, object]], extra_entries: list[dict[str, object]] | None = None) -> dict[str, object]:
    entries: list[dict[str, object]] = [
        {
            "key": '["America/Los_Angeles","2026-12-24","2026-12-30","day"]',
            "summary": {
                "readAt": "2026-12-31T00:00:00.000Z",
                "buckets": buckets,
            },
        }
    ]
    if extra_entries:
        entries.extend(extra_entries)
    return {"version": 1, "entries": entries}


class TokenUsageParserTests(unittest.TestCase):
    def test_sums_seven_day_window_without_double_counting_reasoning(self) -> None:
        payload = make_cache_payload(
            [
                {
                    "day": "2026-12-23",  # outside 7d window (day 8)
                    "provider": "codex",
                    "model": "model-a",
                    "sourcePath": "/tmp/a",
                    "totals": {
                        "uncachedInputTokens": 999999,
                        "cachedInputTokens": 0,
                        "cacheCreationTokens": 0,
                        "outputTokens": 100,
                        "reasoningTokens": 50,
                    },
                },
                {
                    "day": "2026-12-24",  # inside 7d window (start boundary)
                    "provider": "codex",
                    "model": "model-a",
                    "sourcePath": "/tmp/a",
                    "totals": {
                        "uncachedInputTokens": 1000,
                        "cachedInputTokens": 2000,
                        "cacheCreationTokens": 300,
                        "outputTokens": 400,
                        "reasoningTokens": 250,  # already included in outputTokens
                    },
                },
                {
                    "day": "2026-12-30",  # inside 7d window (end boundary)
                    "provider": "claudeAgent",
                    "model": "model-b",
                    "sourcePath": "/tmp/b",
                    "totals": {
                        "uncachedInputTokens": 500,
                        "cachedInputTokens": 0,
                        "cacheCreationTokens": 0,
                        "outputTokens": 100,
                        "reasoningTokens": 0,
                    },
                },
            ]
        )
        result = server.parse_t3_usage_summary(payload, days=7, today=date(2026, 12, 30))
        self.assertEqual(result["totalTokens"], 4300)
        self.assertEqual(result["windowStart"], "2026-12-24")
        self.assertEqual(result["windowEnd"], "2026-12-30")
        self.assertEqual(result["bucketCount"], 2)

    def test_deduplicates_overlapping_cache_entries_keeping_max(self) -> None:
        older_bucket = {
            "day": "2026-12-30",
            "provider": "codex",
            "model": "model-a",
            "sourcePath": "/tmp/a",
            "totals": {
                "uncachedInputTokens": 100,
                "cachedInputTokens": 200,
                "cacheCreationTokens": 0,
                "outputTokens": 50,
            },
        }
        newer_bucket = {
            "day": "2026-12-30",
            "provider": "codex",
            "model": "model-a",
            "sourcePath": "/tmp/a",
            "totals": {
                "uncachedInputTokens": 100,
                "cachedInputTokens": 500,
                "cacheCreationTokens": 0,
                "outputTokens": 100,
            },
        }
        payload = make_cache_payload(
            [older_bucket],
            extra_entries=[{"key": "30d", "summary": {"buckets": [newer_bucket]}}],
        )
        result = server.parse_t3_usage_summary(payload, days=7, today=date(2026, 12, 30))
        self.assertEqual(result["totalTokens"], 700)
        self.assertEqual(result["bucketCount"], 1)

    def test_rejects_invalid_payload(self) -> None:
        with self.assertRaises(ValueError):
            server.parse_t3_usage_summary({"version": 1}, days=7, today=date(2026, 12, 30))


class TokenUsageFetchTests(unittest.TestCase):
    def test_combines_local_and_headnode_caches(self) -> None:
        local_payload = make_cache_payload(
            [
                {
                    "day": "2026-12-30",
                    "provider": "codex",
                    "model": "m1",
                    "sourcePath": "C:/local/a",
                    "totals": {"uncachedInputTokens": 1000, "cachedInputTokens": 0, "cacheCreationTokens": 0, "outputTokens": 200},
                }
            ]
        )
        remote_payload = make_cache_payload(
            [
                {
                    "day": "2026-12-29",
                    "provider": "claudeAgent",
                    "model": "m2",
                    "sourcePath": "/remote/b",
                    "totals": {"uncachedInputTokens": 5000, "cachedInputTokens": 3000, "cacheCreationTokens": 0, "outputTokens": 500},
                }
            ]
        )
        cfg = {
            "location": {"timezone": "America/Los_Angeles"},
            "headnode": {"host": "test-headnode"},
            "tokens": {"enabled": True, "pollSeconds": 1200, "days": 7},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = Path(tmpdir) / "usage-summary-cache-v1.json"
            cache_file.write_text(json.dumps(local_payload), encoding="utf-8")
            completed = subprocess.CompletedProcess(args=["ssh"], returncode=0, stdout=json.dumps(remote_payload))
            with mock.patch("server.subprocess.run", return_value=completed) as run_mock:
                snapshot, prev_remote, had_error = server.fetch_token_usage_snapshot(
                    cfg,
                    today=date(2026, 12, 30),
                    local_cache_path=cache_file,
                )

        self.assertFalse(had_error)
        self.assertTrue(snapshot["ok"])
        self.assertTrue(snapshot["available"])
        self.assertEqual(snapshot["totalTokens"], 9700)
        self.assertEqual(snapshot["sources"], {"local": 1200, "headnode": 8500})
        self.assertEqual(prev_remote, 8500)
        self.assertIn("test-headnode", run_mock.call_args.args[0])

    def test_retains_previous_remote_total_on_transient_ssh_failure(self) -> None:
        local_payload = make_cache_payload(
            [
                {
                    "day": "2026-12-30",
                    "provider": "codex",
                    "model": "m1",
                    "sourcePath": "C:/local/a",
                    "totals": {"uncachedInputTokens": 1000, "cachedInputTokens": 0, "cacheCreationTokens": 0, "outputTokens": 0},
                }
            ]
        )
        cfg = {
            "location": {"timezone": "America/Los_Angeles"},
            "headnode": {"host": "test-headnode"},
            "tokens": {"enabled": True, "pollSeconds": 1200, "days": 7},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = Path(tmpdir) / "usage-summary-cache-v1.json"
            cache_file.write_text(json.dumps(local_payload), encoding="utf-8")
            with mock.patch("server.subprocess.run", side_effect=subprocess.TimeoutExpired("ssh", 15)):
                snapshot, prev_remote, had_error = server.fetch_token_usage_snapshot(
                    cfg,
                    previous_remote=8500,
                    today=date(2026, 12, 30),
                    local_cache_path=cache_file,
                )

        self.assertTrue(had_error)
        self.assertTrue(snapshot["available"])
        self.assertTrue(snapshot["partial"])
        self.assertEqual(snapshot["totalTokens"], 9500)
        self.assertEqual(prev_remote, 8500)

    def test_returns_unavailable_when_no_cache_exists(self) -> None:
        cfg = {
            "location": {"timezone": "America/Los_Angeles"},
            "headnode": {"host": ""},
            "tokens": {"enabled": True, "pollSeconds": 1200, "days": 7},
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            missing_file = Path(tmpdir) / "does-not-exist.json"
            with mock.patch("server.subprocess.run") as run_mock:
                snapshot, prev_remote, had_error = server.fetch_token_usage_snapshot(
                    cfg,
                    today=date(2026, 12, 30),
                    local_cache_path=missing_file,
                )

        run_mock.assert_not_called()
        self.assertFalse(had_error)
        self.assertTrue(snapshot["ok"])
        self.assertFalse(snapshot["available"])
        self.assertIsNone(snapshot["totalTokens"])
        self.assertIsNone(prev_remote)

    def test_disabled_poller_does_not_spawn_thread(self) -> None:
        cfg = {"tokens": {"enabled": False, "pollSeconds": 1200, "days": 7}}
        with mock.patch("server.threading.Thread") as thread_mock:
            server.start_token_usage_poller(cfg)
        thread_mock.assert_not_called()
        snap = server.get_token_usage_snapshot()
        self.assertFalse(snap["available"])
        self.assertFalse(snap["enabled"])


class TokenUsageHttpTests(unittest.TestCase):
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

    def test_serves_api_tokens_endpoint(self) -> None:
        with mock.patch(
            "server.get_token_usage_snapshot",
            return_value={"ok": True, "available": True, "days": 7, "totalTokens": 9293461536},
        ):
            with urllib.request.urlopen(f"{self.base_url}/api/tokens", timeout=2) as response:
                payload = json.load(response)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["available"])
        self.assertEqual(payload["totalTokens"], 9293461536)


if __name__ == "__main__":
    unittest.main()
