import copy
import subprocess
import unittest
from unittest.mock import patch

import server


def sample():
    return {
        "bootId": "boot-one", "uptimeSeconds": 100, "cpuThreads": 32,
        "cpuTicks": [100, 0, 50, 800, 50, 0, 0, 0], "cpuTempC": 52.5,
        "memTotalBytes": 64 * server.GIB, "memAvailableBytes": 48 * server.GIB,
        "diskTotalBytes": 2000 * server.GIB, "diskUsedBytes": 100 * server.GIB,
        "diskAvailableBytes": 1800 * server.GIB,
        "net": {"eth0": [1000000, 500000]},
    }


class HeadnodeSampleTests(unittest.TestCase):
    def test_first_sample_has_capacity_but_no_invented_rates(self):
        result = server.parse_headnode_sample(sample(), None)
        self.assertIsNone(result["cpuPercent"])
        self.assertIsNone(result["netDownMbps"])
        self.assertEqual(result["memUsedGb"], 16)
        self.assertEqual(result["memPercent"], 25)
        self.assertEqual(result["diskPercent"], 5.3)
        self.assertEqual(result["cpuTempC"], 52.5)

    def test_rates_use_elapsed_remote_time_and_exclude_iowait(self):
        previous = sample()
        current = copy.deepcopy(previous)
        current.update(uptimeSeconds=105, cpuTicks=[120, 0, 60, 860, 60, 0, 0, 0])
        current["net"]["eth0"] = [6000000, 1750000]
        result = server.parse_headnode_sample(current, previous)
        self.assertEqual(result["cpuPercent"], 30)
        self.assertEqual(result["netDownMbps"], 8)
        self.assertEqual(result["netUpMbps"], 2)

    def test_reboot_clears_rate_baseline(self):
        current = sample()
        current.update(bootId="boot-two", uptimeSeconds=1)
        result = server.parse_headnode_sample(current, sample())
        self.assertIsNone(result["cpuPercent"])
        self.assertIsNone(result["netDownMbps"])

    def test_interface_changes_and_counter_resets_do_not_spike_traffic(self):
        for net in ({"eth1": [9999999999, 9999999999]}, {"eth0": [0, 0]}):
            with self.subTest(net=net):
                current = sample()
                current.update(net=net, uptimeSeconds=105)
                result = server.parse_headnode_sample(current, sample())
                self.assertIsNone(result["netDownMbps"])

    def test_missing_temperature_keeps_other_stats(self):
        current = sample()
        current["cpuTempC"] = None
        result = server.parse_headnode_sample(current, None)
        self.assertIsNone(result["cpuTempC"])
        self.assertEqual(result["memPercent"], 25)

    def test_invalid_memory_sample_is_rejected(self):
        current = sample()
        current["memTotalBytes"] = 0
        with self.assertRaises(ValueError):
            server.parse_headnode_sample(current, None)

    def test_timeout_returns_offline_without_previous_measurements(self):
        with patch.object(server.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 15)):
            result, previous = server.fetch_headnode_snapshot("test-host", sample())
        self.assertFalse(result["ok"])
        self.assertTrue(result["configured"])
        self.assertNotIn("memPercent", result)
        self.assertIsNone(previous)

    def test_malformed_ssh_output_returns_offline(self):
        with patch.object(server.subprocess, "run") as run:
            run.return_value.stdout = "login banner, not JSON"
            result, previous = server.fetch_headnode_snapshot("test-host")
        self.assertFalse(result["ok"])
        self.assertIsNone(previous)

    def test_no_host_starts_no_ssh_thread(self):
        with patch.object(server.threading, "Thread") as thread:
            server.start_headnode_poller(server.DEFAULT_CONFIG)
        thread.assert_not_called()
        self.assertFalse(server.get_headnode_snapshot()["configured"])


if __name__ == "__main__":
    unittest.main()
