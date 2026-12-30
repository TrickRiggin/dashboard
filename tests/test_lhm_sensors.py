import unittest
from unittest.mock import patch

import server


def sensor(sensor_id, label, temperature):
    return {"SensorId": sensor_id, "Text": label, "Value": f"{temperature} °C"}


def payload(*sensors):
    return {"Text": "Hardware", "Children": list(sensors)}


class LhmSensorTests(unittest.TestCase):
    def test_old_and_new_amd_feeds_prefer_ccd_average_over_tctl(self):
        for average_index in (6, 22):
            with self.subTest(average_index=average_index):
                readings = [sensor("/amdcpu/0/temperature/2", "Core (Tctl/Tdie)", 72)]
                if average_index == 22:
                    readings.append(sensor("/amdcpu/0/temperature/6", "Core #4", 64))
                readings.append(sensor(
                    f"/amdcpu/0/temperature/{average_index}", "CCDs Average (Tdie)", 51.2
                ))
                with patch.object(server, "_fetch_lhm_payload", return_value=payload(*readings)):
                    self.assertEqual(server.get_lhm_cpu_temperature_c(), 51.2)

    def test_preferred_label_must_belong_to_an_amd_cpu_sensor(self):
        readings = payload(
            sensor("/lpc/0/temperature/0", "CCDs Average (Tdie)", 91),
            sensor("/amdcpu/0/temperature/2", "Core (Tctl/Tdie)", 56),
        )
        with patch.object(server, "_fetch_lhm_payload", return_value=readings):
            self.assertEqual(server.get_lhm_cpu_temperature_c(), 56)

    def test_intel_package_fallback_is_preserved(self):
        readings = payload(sensor("/intelcpu/0/temperature/0", "CPU Package", 49))
        with patch.object(server, "_fetch_lhm_payload", return_value=readings):
            self.assertEqual(server.get_lhm_cpu_temperature_c(), 49)

    def test_old_and_new_nvme_labels_choose_hottest_primary(self):
        for label in ("Composite Temperature", "Temperature"):
            with self.subTest(label=label):
                readings = payload(
                    sensor("/nvme/0/temperature/0", label, 40),
                    sensor("/nvme/1/temperature/0", label, 47),
                    sensor("/nvme/1/temperature/1", label, 81),
                    sensor("/nvme/2/temperature/0", "Warning Temperature", 90),
                    sensor("/nvme/3/temperature/0", "Critical Temperature", 100),
                    sensor("/gpu-nvidia/0/temperature/0", "Temperature", 99),
                )
                with patch.object(server, "_fetch_lhm_payload", return_value=readings):
                    self.assertEqual(server.get_lhm_nvme_temperature_c(), 47)

    def test_missing_optional_feed_or_readings_return_none(self):
        for readings in (None, payload(), payload(sensor("/nvme/0/temperature/0", "Temperature", "N/A"))):
            with self.subTest(readings=readings):
                with patch.object(server, "_fetch_lhm_payload", return_value=readings):
                    self.assertIsNone(server.get_lhm_cpu_temperature_c())
                    self.assertIsNone(server.get_lhm_nvme_temperature_c())


if __name__ == "__main__":
    unittest.main()
