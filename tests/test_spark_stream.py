import io
import time
import unittest

import server

END = server.SPARK_SAMPLE_END


def sample(idle_ticks=800, rx=1000, tx=2000):
    return (
        "46, 45, 9.87\n"
        "gmem,1024\n"
        "               total        used        free      shared  buff/cache   available\n"
        "Mem:    130000000000  5000000000 120000000000 0 5000000000 125000000000\n"
        "Swap:   0 0 0\n"
        f"cpu  100 0 50 {idle_ticks} 50 0 0 0 0 0\n"
        "48700\n"
        "46000\n"
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes\n"
        f"  eth0: {rx} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0\n"
        f"{END}\n"
    )


class SparkStreamTests(unittest.TestCase):
    def setUp(self):
        self.host = f"spark-test-{self.id()}"
        self.addCleanup(server._spark_snapshots.pop, self.host, None)

    def test_command_holds_one_session_that_repeats_the_sample(self):
        command = server.spark_stream_command("spark-a", 5)
        remote = command[-1]
        self.assertEqual(command[-2], "spark-a")
        self.assertTrue(remote.startswith("while :; do "))
        self.assertIn(server.SPARK_REMOTE_COMMAND, remote)
        self.assertIn(f"echo {END}; sleep 5; done", remote)
        self.assertIn("ServerAliveInterval=15", command)

    def test_each_marked_block_becomes_a_snapshot_with_rates_between_samples(self):
        state = {"lastOk": 0.0, "error": "Starting up"}
        server.read_spark_stream(self.host, io.StringIO(sample(800, 1000, 2000)), state)
        time.sleep(0.05)  # rates divide by elapsed time; Windows' clock ticks every ~16 ms
        server.read_spark_stream(self.host, io.StringIO(sample(860, 626000, 1252000)), state)
        snapshot = server._spark_snapshots[self.host]
        self.assertTrue(snapshot["ok"])
        self.assertEqual(snapshot["gpuPercent"], 46)
        self.assertEqual(snapshot["gpuTempC"], 45)
        self.assertEqual(snapshot["cpuTempC"], 49)
        self.assertEqual(snapshot["memUsedGb"], 1.0)
        self.assertEqual(snapshot["cpuPercent"], 0.0)
        self.assertIsNotNone(snapshot["netDownMbps"])
        self.assertGreater(state["lastOk"], 0)

    def test_unparseable_block_keeps_the_last_good_snapshot(self):
        state = {"lastOk": 0.0, "error": "Starting up"}
        server.read_spark_stream(self.host, io.StringIO(sample() + f"garbage\n{END}\n"), state)
        self.assertTrue(server._spark_snapshots[self.host]["ok"])

    def test_silence_flags_stale_then_offline(self):
        state = {"lastOk": 0.0, "error": "Starting up"}
        server.read_spark_stream(self.host, io.StringIO(sample()), state)
        state["lastOk"] = time.monotonic() - 20
        server.age_spark_snapshot(self.host, state, 5)
        self.assertTrue(server._spark_snapshots[self.host]["ok"])
        self.assertTrue(server._spark_snapshots[self.host]["stale"])
        state.update(lastOk=time.monotonic() - 50, error="Disconnected")
        server.age_spark_snapshot(self.host, state, 5)
        offline = server._spark_snapshots[self.host]
        self.assertFalse(offline["ok"])
        self.assertEqual(offline["error"], "Disconnected")
        self.assertIsNone(offline["gpuTempC"])


if __name__ == "__main__":
    unittest.main()
