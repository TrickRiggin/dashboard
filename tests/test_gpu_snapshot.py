import unittest
from unittest.mock import patch

import server


class GpuSnapshotTests(unittest.TestCase):
    def setUp(self):
        temperatures = patch.object(
            server, "get_lhm_gpu_temperatures_c",
            return_value={"core": 42, "memoryJunction": 54},
        )
        temperatures.start()
        self.addCleanup(temperatures.stop)

    def snapshot(self, output):
        with patch.object(server.subprocess, "check_output", return_value=output):
            return server.get_gpu_snapshot()

    def test_integer_and_decimal_temperatures_preserve_vram(self):
        for temperature in ("41", "41.73"):
            with self.subTest(temperature=temperature):
                result = self.snapshot(f"2, {temperature}, 1467, 32607, 37.34, 575.00\n")
                self.assertEqual(result["gpuPercent"], 2)
                self.assertEqual(result["gpuTempC"], float(temperature))
                self.assertEqual(result["gpuMemoryUsedMb"], 1467)
                self.assertEqual(result["gpuMemoryTotalMb"], 32607)
                self.assertEqual(result["gpuMemoryPercent"], 4.5)
                self.assertEqual(result["gpuPowerW"], 37.34)
                self.assertEqual(result["gpuPowerLimitW"], 575)
                self.assertEqual(result["gpuMemJunctionC"], 54)

    def test_unavailable_optional_fields_do_not_discard_memory(self):
        for unavailable in ("[N/A]", "N/A", "bad", "nan", "inf", "-1"):
            with self.subTest(unavailable=unavailable):
                result = self.snapshot(
                    f"{unavailable}, {unavailable}, 1467, 32607, {unavailable}, {unavailable}\n"
                )
                self.assertIsNone(result["gpuPercent"])
                self.assertEqual(result["gpuTempC"], 42)
                self.assertEqual(result["gpuMemoryUsedMb"], 1467)
                self.assertEqual(result["gpuMemoryTotalMb"], 32607)
                self.assertEqual(result["gpuMemoryPercent"], 4.5)
                self.assertIsNone(result["gpuPowerW"])
                self.assertIsNone(result["gpuPowerLimitW"])

    def test_missing_memory_keeps_other_gpu_readings(self):
        for used, total in (("[N/A]", "32607"), ("1467", "[N/A]")):
            with self.subTest(used=used, total=total):
                result = self.snapshot(f"2, 41.73, {used}, {total}, 37.34, 575.00\n")
                self.assertEqual(result["gpuPercent"], 2)
                self.assertEqual(result["gpuTempC"], 41.73)
                self.assertEqual(result["gpuPowerW"], 37.34)
                self.assertIsNone(result["gpuMemoryPercent"])
                self.assertEqual(result["gpuMemoryUsedMb"], None if used == "[N/A]" else 1467)
                self.assertEqual(result["gpuMemoryTotalMb"], None if total == "[N/A]" else 32607)

    def test_zero_memory_total_is_unknown(self):
        result = self.snapshot("2, 41.73, 1467, 0, 37.34, 575.00\n")
        self.assertIsNone(result["gpuMemoryPercent"])
        self.assertEqual(result["gpuMemoryUsedMb"], 1467)
        self.assertEqual(result["gpuTempC"], 41.73)

    def test_zero_usage_is_a_valid_reading(self):
        result = self.snapshot("0, 41.73, 0, 32607, 0, 575.00\n")
        self.assertEqual(result["gpuPercent"], 0)
        self.assertEqual(result["gpuMemoryUsedMb"], 0)
        self.assertEqual(result["gpuMemoryPercent"], 0)
        self.assertEqual(result["gpuPowerW"], 0)

    def test_missing_cli_keeps_lhm_temperatures(self):
        with patch.object(server.subprocess, "check_output", side_effect=FileNotFoundError):
            result = server.get_gpu_snapshot()
        self.assertEqual(result["gpuTempC"], 42)
        self.assertEqual(result["gpuMemJunctionC"], 54)
        for field in (
            "gpuPercent", "gpuMemoryUsedMb", "gpuMemoryTotalMb",
            "gpuMemoryPercent", "gpuPowerW", "gpuPowerLimitW",
        ):
            with self.subTest(field=field):
                self.assertIsNone(result[field])


if __name__ == "__main__":
    unittest.main()
