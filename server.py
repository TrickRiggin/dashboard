from __future__ import annotations

import ctypes
import ipaddress
import json
import math
import mimetypes
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment,misc]
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
CONFIG_PATH = ROOT / "config.json"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
mimetypes.add_type("font/woff2", ".woff2")

DEFAULT_CONFIG: dict[str, Any] = {
    "server": {"host": "127.0.0.1", "port": 44771},
    "location": {
        "name": "San Francisco",
        "latitude": 37.7749,
        "longitude": -122.4194,
        "timezone": "America/Los_Angeles",
    },
    "workday": {"start": "09:00", "end": "17:00", "weekdays": [1, 2, 3, 4, 5]},
    "weather": {"cacheSeconds": 600},
    "quiet_hours": {
        "enabled": True,
        "start": "20:00",
        "end": "05:00",
    },
    "spark": {
        "hosts": [],
        "pollSeconds": 5,
        "offlinePollSeconds": 30,
    },
    "headnode": {"host": "", "pollSeconds": 5, "offlinePollSeconds": 30},
    "tokens": {"enabled": True, "pollSeconds": 1200, "days": 7},
}

_last_cpu_sample: tuple[float, int, int] | None = None
_last_cpu_percent = 0.0
_cpu_temp_cache: tuple[float, float | None] | None = None
_weather_cache: tuple[float, dict[str, Any]] | None = None
_node_cache: tuple[float, dict[str, Any]] | None = None
_node_process_cache: tuple[float, list[dict[str, Any]]] | None = None
_dev_cache: tuple[float, dict[str, Any]] | None = None
_github_username: str | None = None
GITHUB_CACHE_SECONDS = 600
_github_cache: tuple[float, dict[str, Any]] | None = None
_github_retry_after = 0.0
_net_samples: dict[int, tuple[float, int, int]] = {}
LIBRE_HARDWARE_MONITOR_URL = "http://127.0.0.1:8085/data.json"
# Match the CPU source the fan curves use:
# AMD Ryzen 9 9950X3D / CCDs Average (Tdie). Tctl (temperature/2) reads the
# instantaneous hottest spot and spikes ~10° above the die average on
# single-core boost bursts — alarming to look at, useless for cooling.
PREFERRED_CPU_TEMPERATURE_LABEL = "ccds average (tdie)"
CPU_PACKAGE_POWER_SENSOR_ID = "/amdcpu/0/power/0"
# The board header LHM labels "CPU Socket" has its thermistor physically
# routed to the bottom intake, barely inside the case — it reads intake air,
# which is effectively room temperature.
AMBIENT_TEMPERATURE_SENSOR_ID = "/lpc/nct6686d/0/temperature/4"
# The 9950X3D's stock PPT — the package power ceiling the SMU enforces. LHM
# reports draw but not the limit, so the reference max lives here.
CPU_PACKAGE_POWER_LIMIT_W = 200.0

# Network adapter types (from iphlpapi MIB_IFROW.dwType)
IF_TYPE_ETHERNET = 6
IF_TYPE_WIFI = 71
IF_OPER_STATUS_OPERATIONAL = 5
UINT32_WRAP = 1 << 32

PROTECTED_NODE_PATTERNS = (
    # Editors / IDEs
    "vscode",
    "visual studio code",
    "cursor",
    # Codex CLI + Codex MCP server
    "@openai/codex",
    "@openai\\codex",
    "codex.js",
    # Known MCP servers (explicit, per-vendor)
    "chrome-devtools-mcp",
    "@playwright/mcp",
    "@playwright\\mcp",
    "context7-mcp",
    "@upstash/context7",
    "@upstash\\context7",
    "oracle-mcp",
    "@steipete/oracle",
    "@steipete\\oracle",
    "@railway/mcp-server",
    "@railway\\mcp-server",
    # Generic catch-alls so future MCPs are auto-protected
    "mcp-server",
    "npm-cache\\_npx",
)

DEV_NODE_PATTERNS = (
    "\\ai stuff\\",
    "\\desktop\\",
    "\\downloads\\",
    "npm-cli.js",
    "pnpm",
    "yarn",
    "vite",
    "next",
    "tsx",
    "ts-node",
    "nodemon",
    "webpack",
    "turbo",
    "react-scripts",
)


def merge_config(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge_config(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return DEFAULT_CONFIG
    with CONFIG_PATH.open("r", encoding="utf-8") as handle:
        return merge_config(DEFAULT_CONFIG, json.load(handle))


def load_dotenv() -> None:
    for candidate in (ROOT / ".env",):
        if not candidate.exists():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if not key:
                continue
            # .env wins over the process environment on purpose: it's the
            # dashboard's source of truth for keys. Otherwise a stale Windows
            # env var (e.g. an old RAILWAY_API_TOKEN) silently overrides the
            # good value here and the tile goes dark with no obvious cause.
            os.environ[key] = value.strip().strip('"').strip("'")
        break


class MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class FileTime(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", ctypes.c_ulong),
        ("dwHighDateTime", ctypes.c_ulong),
    ]


def _filetime_to_int(value: FileTime) -> int:
    return (int(value.dwHighDateTime) << 32) + int(value.dwLowDateTime)


class MibIfRow(ctypes.Structure):
    """Subset/layout of the Win32 MIB_IFROW struct (iphlpapi GetIfTable)."""

    _fields_ = [
        ("wszName", ctypes.c_wchar * 256),
        ("dwIndex", ctypes.c_ulong),
        ("dwType", ctypes.c_ulong),
        ("dwMtu", ctypes.c_ulong),
        ("dwSpeed", ctypes.c_ulong),
        ("dwPhysAddrLen", ctypes.c_ulong),
        ("bPhysAddr", ctypes.c_ubyte * 8),
        ("dwAdminStatus", ctypes.c_ulong),
        ("dwOperStatus", ctypes.c_ulong),
        ("dwLastChange", ctypes.c_ulong),
        ("dwInOctets", ctypes.c_ulong),
        ("dwInUcastPkts", ctypes.c_ulong),
        ("dwInNUcastPkts", ctypes.c_ulong),
        ("dwInDiscards", ctypes.c_ulong),
        ("dwInErrors", ctypes.c_ulong),
        ("dwInUnknownProtos", ctypes.c_ulong),
        ("dwOutOctets", ctypes.c_ulong),
        ("dwOutUcastPkts", ctypes.c_ulong),
        ("dwOutNUcastPkts", ctypes.c_ulong),
        ("dwOutDiscards", ctypes.c_ulong),
        ("dwOutErrors", ctypes.c_ulong),
        ("dwOutQLen", ctypes.c_ulong),
        ("dwDescrLen", ctypes.c_ulong),
        ("bDescr", ctypes.c_ubyte * 256),
    ]


class MibIfTable(ctypes.Structure):
    _fields_ = [
        ("dwNumEntries", ctypes.c_ulong),
        ("table", MibIfRow * 1),
    ]


def get_memory_snapshot() -> dict[str, float | int]:
    status = MemoryStatusEx()
    status.dwLength = ctypes.sizeof(MemoryStatusEx)

    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise ctypes.WinError()

    total = int(status.ullTotalPhys)
    available = int(status.ullAvailPhys)
    used = total - available
    percent = (used / total * 100) if total else 0

    return {
        "memoryPercent": round(percent, 1),
        "taskManagerPercent": int(status.dwMemoryLoad),
        "usedBytes": used,
        "availableBytes": available,
        "totalBytes": total,
        "usedGb": round(used / (1024**3), 2),
        "availableGb": round(available / (1024**3), 2),
        "totalGb": round(total / (1024**3), 2),
    }


def get_cpu_percent() -> float:
    global _last_cpu_percent, _last_cpu_sample

    idle_time = FileTime()
    kernel_time = FileTime()
    user_time = FileTime()

    if not ctypes.windll.kernel32.GetSystemTimes(
        ctypes.byref(idle_time),
        ctypes.byref(kernel_time),
        ctypes.byref(user_time),
    ):
        raise ctypes.WinError()

    now = time.monotonic()
    idle = _filetime_to_int(idle_time)
    total = _filetime_to_int(kernel_time) + _filetime_to_int(user_time)
    current = (now, idle, total)

    if _last_cpu_sample is None:
        _last_cpu_sample = current
        return 0.0

    previous_time, previous_idle, previous_total = _last_cpu_sample
    if now - previous_time < 0.25:
        return _last_cpu_percent

    _last_cpu_sample = current
    total_delta = total - previous_total
    idle_delta = idle - previous_idle
    if total_delta <= 0:
        return _last_cpu_percent

    _last_cpu_percent = round(max(0.0, min(100.0, (1.0 - (idle_delta / total_delta)) * 100.0)), 1)
    return _last_cpu_percent


def _temperature_from_lhm_value(value: object) -> float | None:
    text = str(value or "").strip()
    if "°C" not in text:
        return None
    try:
        return float(text.replace("°C", "").strip())
    except ValueError:
        return None


def _watts_from_lhm_value(value: object) -> float | None:
    text = str(value or "").strip()
    if not text.endswith("W"):
        return None
    try:
        return float(text[:-1].strip())
    except ValueError:
        return None


def _walk_lhm_nodes(node: dict[str, Any], path: str = "") -> list[tuple[str, dict[str, Any]]]:
    label = str(node.get("Text") or "")
    current_path = f"{path} / {label}" if path else label
    nodes = [(current_path, node)]
    for child in node.get("Children") or []:
        if isinstance(child, dict):
            nodes.extend(_walk_lhm_nodes(child, current_path))
    return nodes


_lhm_payload_cache: tuple[float, dict[str, Any] | None] | None = None
_lhm_last_good_payload: tuple[float, dict[str, Any]] | None = None


def _fetch_lhm_payload() -> dict[str, Any] | None:
    global _lhm_payload_cache, _lhm_last_good_payload

    now = time.monotonic()
    if _lhm_payload_cache:
        age = now - _lhm_payload_cache[0]
        # Fresh reads are shared across the CPU and GPU temperature readers so
        # one /api/system poll never fetches the feed twice; failures are held
        # longer so a stopped LibreHardwareMonitor doesn't add a connection
        # attempt to every poll.
        ttl = 1.2 if _lhm_payload_cache[1] is not None else 10.0
        if age < ttl:
            return _lhm_payload_cache[1]

    try:
        request = urllib.request.Request(
            LIBRE_HARDWARE_MONITOR_URL,
            headers={"User-Agent": "XeneonDashboard/1.0"},
        )
        with urllib.request.urlopen(request, timeout=2.5) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        payload = None

    if payload is not None:
        _lhm_last_good_payload = (now, payload)
    elif _lhm_last_good_payload and now - _lhm_last_good_payload[0] < 20.0:
        # An all-core load can starve LHM past the timeout right when the
        # readings matter most; a briefly stale value beats a blank gauge.
        payload = _lhm_last_good_payload[1]

    _lhm_payload_cache = (now, payload)
    return payload


def get_lhm_cpu_temperature_c() -> float | None:
    payload = _fetch_lhm_payload()
    if payload is None:
        return None

    candidates: list[tuple[int, float]] = []
    for path, node in _walk_lhm_nodes(payload):
        value = _temperature_from_lhm_value(node.get("Value"))
        if value is None:
            continue

        label = str(node.get("Text") or "")
        lower_path = path.lower()
        lower_label = label.strip().lower()
        if "distance to tjmax" in lower_label or "gpu" in lower_path:
            continue
        if value <= 0:
            # Unpopulated motherboard probe headers (e.g. the NCT6686D "CPU"
            # sensor with nothing attached) report 0.0 °C — never a plausible
            # reading on a live CPU, so don't let them outscore real sensors.
            continue

        # AMD temperature indices change between LHM versions. Match the
        # semantic label within AMD CPU sensors so we keep FanControl's CCD
        # average rather than a per-core reading or the spikier Tctl value.
        sensor_id = str(node.get("SensorId") or "").lower()
        if (sensor_id.startswith("/amdcpu/") and "/temperature/" in sensor_id
                and lower_label == PREFERRED_CPU_TEMPERATURE_LABEL):
            return round(value, 1)

        score = 0
        if "intel core" in lower_path or "ryzen" in lower_path or "cpu" in lower_path:
            score += 20
        if lower_label == "cpu package":
            score += 100
        elif lower_label.startswith("core (tctl"):
            # Useful fallback on Ryzen systems when the CCD average is absent.
            score += 95
        elif lower_label == "core max":
            score += 90
        elif lower_label == "core average":
            score += 80
        elif lower_label.startswith("ccds max"):
            score += 75
        elif lower_label.startswith("ccds average"):
            score += 70
        elif "cpu" in lower_label:
            score += 65
        elif "p-core" in lower_label or "e-core" in lower_label:
            score += 45

        if score:
            candidates.append((score, value))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0], reverse=True)
    return round(candidates[0][1], 1)


def get_cpu_temperature_c() -> float | None:
    global _cpu_temp_cache

    now = time.monotonic()
    if _cpu_temp_cache and now - _cpu_temp_cache[0] < 10:
        return _cpu_temp_cache[1]

    value = get_lhm_cpu_temperature_c()
    if value is not None:
        _cpu_temp_cache = (now, value)
        return value

    script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$namespaces = @('root\LibreHardwareMonitor', 'root\OpenHardwareMonitor')
$preferred = @('CPU Package', 'Core Max', 'CPU Core', 'CPU')
foreach ($namespace in $namespaces) {
    $sensors = Get-CimInstance -Namespace $namespace -ClassName Sensor |
        Where-Object { $_.SensorType -eq 'Temperature' -and $_.Value -ne $null }
    foreach ($name in $preferred) {
        $match = $sensors | Where-Object { $_.Name -like "*$name*" } | Select-Object -First 1
        if ($match) {
            [math]::Round([double]$match.Value, 0)
            exit 0
        }
    }
}
"""
    try:
        output = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", script],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        ).strip()
        value = float(output.splitlines()[0]) if output else None
    except Exception:
        value = None

    _cpu_temp_cache = (now, value)
    return value


def get_lhm_cpu_power_w() -> float | None:
    payload = _fetch_lhm_payload()
    if payload is None:
        return None
    for _path, node in _walk_lhm_nodes(payload):
        if str(node.get("SensorId") or "") == CPU_PACKAGE_POWER_SENSOR_ID:
            return _watts_from_lhm_value(node.get("Value"))
    return None


def get_lhm_ambient_temperature_c() -> float | None:
    payload = _fetch_lhm_payload()
    if payload is None:
        return None
    for _path, node in _walk_lhm_nodes(payload):
        if str(node.get("SensorId") or "") == AMBIENT_TEMPERATURE_SENSOR_ID:
            return _temperature_from_lhm_value(node.get("Value"))
    return None


def get_lhm_nvme_temperature_c() -> float | None:
    # LHM renamed the primary NVMe reading from "Composite Temperature" to
    # "Temperature". Index 0 is the primary; ignore auxiliary sensors and
    # warning/critical thresholds, then take the hottest drive.
    payload = _fetch_lhm_payload()
    if payload is None:
        return None
    hottest: float | None = None
    for _path, node in _walk_lhm_nodes(payload):
        sensor_id = str(node.get("SensorId") or "").lower().split("/")
        if (len(sensor_id) != 5 or sensor_id[1] != "nvme"
                or not sensor_id[2].isdigit() or sensor_id[3:] != ["temperature", "0"]):
            continue
        if str(node.get("Text") or "").strip().lower() not in {"composite temperature", "temperature"}:
            continue
        value = _temperature_from_lhm_value(node.get("Value"))
        if value is not None and (hottest is None or value > hottest):
            hottest = value
    return hottest


def get_lhm_gpu_temperatures_c() -> dict[str, float | None]:
    # nvidia-smi only reports the core diode. Blackwell (RTX 5090) has no hot
    # spot sensor, but the GDDR7 memory junction reading still comes through
    # LibreHardwareMonitor's NvThermalSensors, so pull it from the same feed
    # the CPU temp uses.
    temps: dict[str, float | None] = {
        "core": None,
        "memoryJunction": None,
    }
    payload = _fetch_lhm_payload()
    if payload is None:
        return temps

    for _path, node in _walk_lhm_nodes(payload):
        if not str(node.get("SensorId") or "").startswith("/gpu-nvidia/"):
            continue
        value = _temperature_from_lhm_value(node.get("Value"))
        if value is None:
            continue
        label = str(node.get("Text") or "").strip().lower()
        if label == "gpu core":
            temps["core"] = value
        elif label == "gpu memory junction":
            temps["memoryJunction"] = value
    return temps


def get_gpu_snapshot() -> dict[str, float | int | None]:
    lhm_temps = get_lhm_gpu_temperatures_c()
    thermal_extras = {
        "gpuMemJunctionC": lhm_temps["memoryJunction"],
    }
    try:
        output = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total,power.draw,power.limit",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
            creationflags=CREATE_NO_WINDOW,
        )
        first_line = output.strip().splitlines()[0]
        parts = [part.strip() for part in first_line.split(",")]

        def _number(index: int) -> float | None:
            if index >= len(parts):
                return None
            try:
                value = float(parts[index])
            except ValueError:
                return None  # nvidia-smi reports "[N/A]" on some boards
            return value if math.isfinite(value) and value >= 0 else None

        # Driver releases can add decimal precision (including temperature).
        # An unsupported reading must not discard the other GPU metrics.
        gpu_load, temp, used_memory, total_memory = [_number(i) for i in range(4)]
        memory_percent = (
            round(used_memory / total_memory * 100, 1)
            if used_memory is not None and total_memory is not None and total_memory > 0
            else None
        )

        return {
            "gpuPercent": gpu_load,
            "gpuTempC": temp if temp is not None else lhm_temps["core"],
            "gpuMemoryUsedMb": used_memory,
            "gpuMemoryTotalMb": total_memory,
            "gpuMemoryPercent": memory_percent,
            "gpuPowerW": _number(4),
            "gpuPowerLimitW": _number(5),
            **thermal_extras,
        }
    except Exception:
        return {
            "gpuPercent": None,
            "gpuTempC": lhm_temps["core"],
            "gpuMemoryUsedMb": None,
            "gpuMemoryTotalMb": None,
            "gpuMemoryPercent": None,
            "gpuPowerW": None,
            "gpuPowerLimitW": None,
            **thermal_extras,
        }


# ---------------------------------------------------------------------------
# Antec Flux Pro "Vortex View" case display — the little front-panel CPU/GPU
# temp readout. Antec's iUnity normally drives it; the wire protocol is
# public knowledge (reverse-engineered by several open-source projects):
# a 12-byte packet to the vendor HID device (VID 0x2022 / PID 0x0522),
# once a second:
#   55 AA 01 01 06  <cpu tens,ones,tenths>  <gpu tens,ones,tenths>  <sum%256>
# Digit bytes of 0xEE render as "--.-". Temps come from the same cached LHM
# fetch the dashboard tiles use, so the case display always agrees with the
# XENEON. The display holds the last packet it received, so a dead server
# leaves stale digits, not a blank panel.
# ---------------------------------------------------------------------------

ANTEC_DISPLAY_VID_PID = "vid_2022&pid_0522"
ANTEC_DISPLAY_INTERVAL_S = 1.0
ANTEC_DISPLAY_RETRY_S = 5.0


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _SpDeviceInterfaceData(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint32),
        ("InterfaceClassGuid", _Guid),
        ("Flags", ctypes.c_uint32),
        ("Reserved", ctypes.c_void_p),
    ]


class _HidpCaps(ctypes.Structure):
    _fields_ = [
        ("Usage", ctypes.c_uint16),
        ("UsagePage", ctypes.c_uint16),
        ("InputReportByteLength", ctypes.c_uint16),
        ("OutputReportByteLength", ctypes.c_uint16),
        ("FeatureReportByteLength", ctypes.c_uint16),
        ("Reserved", ctypes.c_uint16 * 17),
        ("NumberLinkCollectionNodes", ctypes.c_uint16),
        ("NumberInputButtonCaps", ctypes.c_uint16),
        ("NumberInputValueCaps", ctypes.c_uint16),
        ("NumberInputDataIndices", ctypes.c_uint16),
        ("NumberOutputButtonCaps", ctypes.c_uint16),
        ("NumberOutputValueCaps", ctypes.c_uint16),
        ("NumberOutputDataIndices", ctypes.c_uint16),
        ("NumberFeatureButtonCaps", ctypes.c_uint16),
        ("NumberFeatureValueCaps", ctypes.c_uint16),
        ("NumberFeatureDataIndices", ctypes.c_uint16),
    ]


_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def _hid_win32() -> tuple[Any, Any, Any]:
    """setupapi/hid/kernel32 with pointer-safe signatures for the calls we use.

    Handles are pointer-sized; without explicit restype declarations ctypes
    truncates them to 32-bit ints on 64-bit Windows and every call after
    silently fails.
    """
    setupapi = ctypes.windll.setupapi
    hid = ctypes.windll.hid
    kernel32 = ctypes.windll.kernel32

    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(_Guid),
        ctypes.c_uint32,
        ctypes.POINTER(_SpDeviceInterfaceData),
    ]
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_SpDeviceInterfaceData),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    ]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

    hid.HidD_GetPreparsedData.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
    hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(_HidpCaps)]

    kernel32.CreateFileW.restype = ctypes.c_void_p
    kernel32.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel32.WriteFile.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    return setupapi, hid, kernel32


def _antec_display_device_paths() -> list[str]:
    setupapi, hid, _kernel32 = _hid_win32()

    guid = _Guid()
    hid.HidD_GetHidGuid(ctypes.byref(guid))

    DIGCF_PRESENT = 0x02
    DIGCF_DEVICEINTERFACE = 0x10
    dev_info = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if not dev_info or dev_info == _INVALID_HANDLE_VALUE:
        return []

    paths: list[str] = []
    try:
        index = 0
        while True:
            iface = _SpDeviceInterfaceData()
            iface.cbSize = ctypes.sizeof(_SpDeviceInterfaceData)
            if not setupapi.SetupDiEnumDeviceInterfaces(
                dev_info, None, ctypes.byref(guid), index, ctypes.byref(iface)
            ):
                break
            index += 1

            needed = ctypes.c_uint32(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                dev_info, ctypes.byref(iface), None, 0, ctypes.byref(needed), None
            )
            if needed.value == 0:
                continue
            # SP_DEVICE_INTERFACE_DETAIL_DATA_W: DWORD cbSize, then the path.
            # cbSize must be 8 on 64-bit (4-byte DWORD + one WCHAR, padded).
            detail = ctypes.create_string_buffer(needed.value)
            ctypes.cast(detail, ctypes.POINTER(ctypes.c_uint32))[0] = 8
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                dev_info, ctypes.byref(iface), detail, needed, None, None
            ):
                continue
            path = ctypes.wstring_at(ctypes.addressof(detail) + 4)
            if ANTEC_DISPLAY_VID_PID in path.lower():
                paths.append(path)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(dev_info)
    return paths


def _open_antec_display() -> tuple[int, int] | None:
    """Open the display's HID interface. Returns (handle, output report length)."""
    _setupapi, hid, kernel32 = _hid_win32()

    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    FILE_SHARE_READ_WRITE = 0x03
    OPEN_EXISTING = 3

    for path in _antec_display_device_paths():
        handle = kernel32.CreateFileW(
            path,
            GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if not handle or handle == _INVALID_HANDLE_VALUE:
            continue
        preparsed = ctypes.c_void_p()
        report_length = 0
        if hid.HidD_GetPreparsedData(handle, ctypes.byref(preparsed)):
            caps = _HidpCaps()
            HIDP_STATUS_SUCCESS = 0x00110000
            if hid.HidP_GetCaps(preparsed, ctypes.byref(caps)) == HIDP_STATUS_SUCCESS:
                report_length = caps.OutputReportByteLength
            hid.HidD_FreePreparsedData(preparsed)
        if report_length >= 13:  # report id byte + the 12-byte packet
            return handle, report_length
        kernel32.CloseHandle(handle)
    return None


def _encode_display_temp(value: float | None) -> tuple[int, int, int]:
    if value is None or value <= 0:
        return (0xEE, 0xEE, 0xEE)  # renders as --.-
    tenths = min(round(value * 10), 999)  # display caps out at 99.9
    return (tenths // 100, (tenths // 10) % 10, tenths % 10)


def _build_display_packet(cpu: float | None, gpu: float | None) -> bytes:
    payload = [0x55, 0xAA, 0x01, 0x01, 0x06]
    payload.extend(_encode_display_temp(cpu))
    payload.extend(_encode_display_temp(gpu))
    payload.append(sum(payload) & 0xFF)
    return bytes(payload)


def antec_display_loop() -> None:
    _setupapi, _hid, kernel32 = _hid_win32()
    device: tuple[int, int] | None = None
    announced = False
    while True:
        if device is None:
            device = _open_antec_display()
            if device is None:
                time.sleep(ANTEC_DISPLAY_RETRY_S)
                continue
            if not announced:
                print("Antec Vortex View display connected")
                announced = True

        handle, report_length = device
        cpu = get_lhm_cpu_temperature_c()
        if cpu is None:
            cpu = get_cpu_temperature_c()
        gpu = get_lhm_gpu_temperatures_c()["core"]

        # Report id 0x00 first, then the packet, padded to the report size.
        buffer = (b"\x00" + _build_display_packet(cpu, gpu)).ljust(report_length, b"\x00")
        written = ctypes.c_uint32(0)
        ok = kernel32.WriteFile(
            handle, buffer, len(buffer), ctypes.byref(written), None
        )
        if not ok or written.value != len(buffer):
            # Unplugged or claimed by something else — reconnect with backoff.
            kernel32.CloseHandle(handle)
            device = None
            time.sleep(ANTEC_DISPLAY_RETRY_S)
            continue
        time.sleep(ANTEC_DISPLAY_INTERVAL_S)


def start_antec_display() -> None:
    threading.Thread(target=antec_display_loop, daemon=True).start()


def list_node_processes(use_cache: bool = True) -> list[dict[str, Any]]:
    global _node_process_cache

    now = time.monotonic()
    if use_cache and _node_process_cache and now - _node_process_cache[0] < 15:
        return _node_process_cache[1]

    script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$processes = Get-CimInstance Win32_Process -Filter "name = 'node.exe'" |
    ForEach-Object {
        [pscustomobject]@{
            pid = $_.ProcessId
            parentPid = $_.ParentProcessId
            commandLine = $_.CommandLine
            workingSetBytes = [int64]$_.WorkingSetSize
        }
    }
$processes | ConvertTo-Json -Compress
"""
    try:
        output = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", script],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        ).strip()
        if not output:
            processes: list[dict[str, Any]] = []
        else:
            raw = json.loads(output)
            processes = raw if isinstance(raw, list) else [raw]
    except Exception:
        processes = []

    _node_process_cache = (now, processes)
    return processes


def is_protected_node_process(process: dict[str, Any]) -> bool:
    command = str(process.get("commandLine") or "").lower()
    return any(pattern in command for pattern in PROTECTED_NODE_PATTERNS)


def is_killable_node_process(process: dict[str, Any]) -> bool:
    command = str(process.get("commandLine") or "").lower()
    if not command or is_protected_node_process(process):
        return False
    return any(pattern in command for pattern in DEV_NODE_PATTERNS)


def _bytes_to_gb(value: int | float) -> float:
    return round(float(value) / (1024**3), 2)


def get_node_snapshot(use_cache: bool = True) -> dict[str, float | int]:
    global _node_cache

    now = time.monotonic()
    if use_cache and _node_cache and now - _node_cache[0] < 15:
        return _node_cache[1]

    processes = list_node_processes(use_cache=use_cache)
    total_memory = sum(int(process.get("workingSetBytes") or 0) for process in processes)
    killable = [process for process in processes if is_killable_node_process(process)]
    protected = [process for process in processes if is_protected_node_process(process)]
    killable_memory = sum(int(process.get("workingSetBytes") or 0) for process in killable)
    protected_memory = sum(int(process.get("workingSetBytes") or 0) for process in protected)

    snapshot = {
        "nodeProcesses": len(processes),
        "nodeMemoryGb": _bytes_to_gb(total_memory),
        "killableNodeProcesses": len(killable),
        "killableNodeMemoryGb": _bytes_to_gb(killable_memory),
        "protectedNodeProcesses": len(protected),
        "protectedNodeMemoryGb": _bytes_to_gb(protected_memory),
    }
    _node_cache = (now, snapshot)
    return snapshot


def kill_node_processes(mode: str = "dev") -> dict[str, Any]:
    global _node_cache, _node_process_cache

    processes = list_node_processes(use_cache=False)
    killable = processes if mode == "all" else [process for process in processes if is_killable_node_process(process)]
    before = get_node_snapshot(use_cache=False)
    if not killable:
        target = "node.exe" if mode == "all" else "dev node.exe"
        return {
            "ok": True,
            "killedProcesses": 0,
            "mode": mode,
            "before": before,
            "after": before,
            "message": f"No killable {target} processes were running.",
        }

    results = []
    for process in killable:
        pid = str(process.get("pid"))
        if not pid.isdigit():
            continue
        result = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", pid],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        results.append(
            {
                "pid": int(pid),
                "returnCode": result.returncode,
                "stdout": result.stdout.strip(),
                "stderr": result.stderr.strip(),
            }
        )

    _node_cache = None
    _node_process_cache = None
    time.sleep(0.35)
    after = get_node_snapshot(use_cache=False)
    after_target_count = int(after["nodeProcesses"] if mode == "all" else after["killableNodeProcesses"])

    return {
        "ok": all(item["returnCode"] == 0 for item in results),
        "killedProcesses": max(0, len(killable) - after_target_count),
        "mode": mode,
        "before": before,
        "after": after,
        "results": results,
    }


def _read_if_rows() -> list[MibIfRow]:
    iphlpapi = ctypes.windll.iphlpapi
    size = ctypes.c_ulong(0)
    # First call with a NULL table pointer just to learn the required buffer size.
    iphlpapi.GetIfTable(None, ctypes.byref(size), False)
    if size.value == 0:
        return []

    buffer = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetIfTable(buffer, ctypes.byref(size), False) != 0:
        return []

    table = ctypes.cast(buffer, ctypes.POINTER(MibIfTable)).contents
    count = int(table.dwNumEntries)
    if count <= 0:
        return []

    rows = ctypes.cast(
        ctypes.byref(buffer, MibIfTable.table.offset),
        ctypes.POINTER(MibIfRow * count),
    ).contents
    return list(rows)


def get_network_snapshot() -> dict[str, Any]:
    """Per-poll Ethernet/Wi-Fi throughput from iphlpapi byte counters.

    Diffs each adapter's cumulative octet counters against the previous reading
    (kept in `_net_samples`) to derive bytes/sec, mirroring how CPU% is sampled.
    Auto-selects the busiest active adapter; falls back to the one with the most
    lifetime traffic when everything is idle so the bar stays on the primary NIC.
    """

    empty = {
        "netDownMbps": None,
        "netUpMbps": None,
        "netPercent": None,
        "netLinkMbps": None,
        "netAdapter": None,
    }

    now = time.monotonic()
    try:
        rows = _read_if_rows()
    except Exception:
        return empty

    best: tuple[float, float, int, str] | None = None
    best_rate = -1.0
    fallback: tuple[float, float, int, str] | None = None
    fallback_octets = -1

    for row in rows:
        if int(row.dwType) not in (IF_TYPE_ETHERNET, IF_TYPE_WIFI):
            continue
        if int(row.dwOperStatus) != IF_OPER_STATUS_OPERATIONAL:
            continue

        index = int(row.dwIndex)
        in_oct = int(row.dwInOctets)
        out_oct = int(row.dwOutOctets)
        link_bps = int(row.dwSpeed)
        name = str(row.wszName)

        prev = _net_samples.get(index)
        _net_samples[index] = (now, in_oct, out_oct)

        if in_oct + out_oct > fallback_octets:
            fallback_octets = in_oct + out_oct
            fallback = (0.0, 0.0, link_bps, name)

        if prev:
            prev_t, prev_in, prev_out = prev
            elapsed = now - prev_t
            if elapsed >= 0.2:
                # Counters are 32-bit and wrap at 4 GiB; modulo handles a single wrap.
                down_bps = ((in_oct - prev_in) % UINT32_WRAP) * 8 / elapsed
                up_bps = ((out_oct - prev_out) % UINT32_WRAP) * 8 / elapsed
                rate = down_bps + up_bps
                if rate > best_rate:
                    best_rate = rate
                    best = (down_bps, up_bps, link_bps, name)

    chosen = best if best is not None else fallback
    if chosen is None:
        return empty

    down_bps, up_bps, link_bps, name = chosen
    percent = None
    if link_bps:
        percent = max(0.0, min(100.0, (down_bps + up_bps) / link_bps * 100))

    return {
        "netDownMbps": round(down_bps / 1_000_000, 1),
        "netUpMbps": round(up_bps / 1_000_000, 1),
        "netPercent": round(percent, 1) if percent is not None else None,
        "netLinkMbps": round(link_bps / 1_000_000) if link_bps else None,
        "netAdapter": name,
    }


_spark_lock = threading.Lock()
_spark_hosts: list[str] = []
_spark_snapshots: dict[str, dict[str, Any]] = {}

# One SSH round trip fetches everything: GPU util/temp/power from nvidia-smi,
# per-process GPU memory (compute apps), unified-memory total from free,
# cumulative CPU ticks from /proc/stat, SoC thermal zones, and NIC counters.
# GB10 reports memory.used/total as [N/A] — the number that matches SparkDash
# "VRAM" is the sum of compute-process GPU Memory from nvidia-smi (llama-server,
# ggml-rpc-server, etc.), not `free`'s used column (that includes page cache
# and inflates a sharded model to ~whole RAM). Total is still RAM in GiB
# because that's the unified pool (121.7 GiB). Thermal zones are unlabeled
# acpitz sensors on the Grace CPU; the hottest one stands in for "CPU temp".
SPARK_REMOTE_COMMAND = (
    "nvidia-smi --query-gpu=utilization.gpu,temperature.gpu,power.draw"
    " --format=csv,noheader,nounits;"
    " nvidia-smi --query-compute-apps=used_gpu_memory --format=csv,noheader,nounits"
    " | sed 's/^/gmem,/';"
    " free -b; head -1 /proc/stat;"
    " cat /sys/class/thermal/thermal_zone*/temp; cat /proc/net/dev"
)
GIB = 1024 ** 3

# Previous /proc/stat and /proc/net/dev samples per host — CPU% and NET Mbps
# are deltas between consecutive polls, so each host's first poll reports
# None. Only that host's own poll thread touches its entry, so no lock.
_spark_cpu_samples: dict[str, tuple[int, int]] = {}
_spark_net_samples: dict[str, tuple[float, int, int]] = {}

# Each Spark gets one long-lived SSH session that reruns SPARK_REMOTE_COMMAND
# every poll interval and ends each sample with SPARK_SAMPLE_END. A fresh login
# per poll grew polkitd on the Sparks by about 5 KB per login (about 90 MB a
# day at a 5 s poll); one open session costs one login.
SPARK_SAMPLE_END = "@@spark-sample-end@@"

# A model load on the Spark starves sshd (128 GB unified memory under reclaim
# pressure), so a fresh handshake can fail even though the box is fine; an open
# session usually keeps delivering. After SPARK_OFFLINE_AFTER silent poll
# intervals the last good snapshot is flagged stale; after
# SPARK_OFFLINE_SECONDS it is replaced by an offline one. A session silent for
# SPARK_RESTART_SECONDS is replaced. A session shorter than
# SPARK_HEALTHY_SESSION_SECONDS waits the offline interval before reconnecting,
# so a flapping host cannot churn logins.
SPARK_OFFLINE_AFTER = 3
SPARK_OFFLINE_SECONDS = 45
SPARK_RESTART_SECONDS = 60
SPARK_HEALTHY_SESSION_SECONDS = 60


def _spark_cpu_percent(host: str, stat_line: str) -> float | None:
    fields = [int(part) for part in stat_line.split()[1:] if part.isdigit()]
    if len(fields) < 5:
        return None
    total = sum(fields[:8])
    idle = fields[3] + fields[4]  # idle + iowait

    previous = _spark_cpu_samples.get(host)
    _spark_cpu_samples[host] = (total, idle)
    if previous is None:
        return None
    total_delta = total - previous[0]
    idle_delta = idle - previous[1]
    if total_delta <= 0:
        return None
    return round(max(0.0, min(100.0, (1.0 - idle_delta / total_delta) * 100.0)), 1)


def _spark_net_mbps(host: str, rx_bytes: int, tx_bytes: int) -> tuple[float, float] | None:
    now = time.monotonic()
    previous = _spark_net_samples.get(host)
    _spark_net_samples[host] = (now, rx_bytes, tx_bytes)
    if previous is None:
        return None
    elapsed = now - previous[0]
    if elapsed <= 0:
        return None
    # max(0, …) absorbs counter resets after a Spark reboot.
    down = max(0, rx_bytes - previous[1]) * 8 / elapsed / 1e6
    up = max(0, tx_bytes - previous[2]) * 8 / elapsed / 1e6
    return round(down, 1), round(up, 1)


def _empty_spark_snapshot(host: str, error: str | None = None) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "ok": False,
        "host": host,
        "cpuPercent": None,
        "cpuTempC": None,
        "gpuPercent": None,
        "gpuTempC": None,
        "gpuPowerW": None,
        "memUsedGb": None,
        "memTotalGb": None,
        "memPercent": None,
        "netDownMbps": None,
        "netUpMbps": None,
        "updatedAt": datetime.now(timezone.utc).isoformat(),
    }
    if error:
        snapshot["error"] = error
    return snapshot


def parse_spark_output(host: str, output: str) -> dict[str, Any]:
    base = _empty_spark_snapshot(host)
    try:
        thermal_millideg: list[int] = []
        gpu_mem_mib = 0.0
        net_rx = net_tx = 0
        saw_net = False
        for line in output.splitlines():
            line = line.strip()
            if line.startswith("gmem,"):
                raw = line.split(",", 1)[1].strip().replace("MiB", "").strip()
                try:
                    gpu_mem_mib += float(raw)
                except ValueError:
                    pass
            elif line.startswith("Mem:"):
                parts = line.split()
                total = int(parts[1])
                base["memTotalGb"] = round(total / GIB, 1)
            elif line.startswith("cpu "):
                base["cpuPercent"] = _spark_cpu_percent(host, line)
            elif line.isdigit():
                thermal_millideg.append(int(line))
            elif ":" in line:
                # /proc/net/dev row: "iface: rx_bytes … tx_bytes …" with 16
                # counters after the colon (free's "Swap:" row has 3, so the
                # field-count check filters it out). Virtual interfaces are
                # skipped: tailnet traffic hits both tailscale0 (payload) and
                # the physical NIC (WireGuard UDP), so counting them all would
                # read ~2x during exactly the transfers this readout exists
                # to watch; docker bridges triple-count container traffic.
                name, _, counters = line.partition(":")
                iface = name.strip()
                fields = counters.split()
                if (
                    len(fields) >= 16
                    and fields[0].isdigit()
                    and not iface.startswith(("lo", "tailscale", "docker", "veth", "br-"))
                ):
                    net_rx += int(fields[0])
                    net_tx += int(fields[8])
                    saw_net = True
            elif "," in line and not line.startswith("total"):
                parts = [part.strip() for part in line.split(",")]
                gpu_util, gpu_temp = parts[:2]
                if gpu_util.isdigit():
                    base["gpuPercent"] = int(gpu_util)
                if gpu_temp.isdigit():
                    base["gpuTempC"] = int(gpu_temp)
                # power.draw is a float ("10.32") or "[N/A]" on older drivers.
                if len(parts) >= 3:
                    try:
                        base["gpuPowerW"] = round(float(parts[2]), 1)
                    except ValueError:
                        pass
        if thermal_millideg:
            base["cpuTempC"] = round(max(thermal_millideg) / 1000)
        if saw_net:
            rates = _spark_net_mbps(host, net_rx, net_tx)
            if rates is not None:
                base["netDownMbps"], base["netUpMbps"] = rates
        base["memUsedGb"] = round(gpu_mem_mib / 1024, 1)
        total_gb = base["memTotalGb"]
        if total_gb:
            base["memPercent"] = round(min(100.0, base["memUsedGb"] / total_gb * 100), 1)
        else:
            base["memPercent"] = 0
        base["ok"] = base["memTotalGb"] is not None
        if not base["ok"]:
            base["error"] = "Unparseable output"
    except Exception as error:
        base["error"] = str(error)
    return base


def spark_stream_command(host: str, interval: int) -> list[str]:
    return [
        "ssh", "-T",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=2",
        host,
        f"while :; do {SPARK_REMOTE_COMMAND}; echo {SPARK_SAMPLE_END}; sleep {interval}; done",
    ]


def read_spark_stream(host: str, stream: Any, state: dict[str, Any]) -> None:
    lines: list[str] = []
    for line in stream:
        if line.strip() != SPARK_SAMPLE_END:
            lines.append(line)
            continue
        snapshot = parse_spark_output(host, "".join(lines))
        lines = []
        if snapshot["ok"]:
            state["lastOk"] = time.monotonic()
            with _spark_lock:
                _spark_snapshots[host] = snapshot


def age_spark_snapshot(host: str, state: dict[str, Any], interval: int) -> None:
    silent = time.monotonic() - state["lastOk"]
    with _spark_lock:
        current = _spark_snapshots.get(host)
        if silent > SPARK_OFFLINE_SECONDS:
            if current is None or current.get("ok") or current.get("error") != state["error"]:
                _spark_snapshots[host] = _empty_spark_snapshot(host, state["error"])
        elif silent > interval * SPARK_OFFLINE_AFTER and current is not None and current.get("ok"):
            current["stale"] = True


def spark_poll_loop(host: str, interval: int, offline_interval: int) -> None:
    command = spark_stream_command(host, interval)
    state: dict[str, Any] = {"lastOk": time.monotonic(), "error": "Starting up"}
    while True:
        started = time.monotonic()
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as error:
            state["error"] = type(error).__name__
        else:
            reader = threading.Thread(
                target=read_spark_stream, args=(host, process.stdout, state), daemon=True
            )
            reader.start()
            killed = False
            while process.poll() is None:
                time.sleep(1)
                age_spark_snapshot(host, state, interval)
                if time.monotonic() - max(state["lastOk"], started) > SPARK_RESTART_SECONDS:
                    killed = True
                    process.kill()
            reader.join(timeout=5)
            if killed:
                state["error"] = "No samples"
            else:
                state["error"] = "Disconnected" if state["lastOk"] >= started else "Unreachable"
        healthy = time.monotonic() - started > SPARK_HEALTHY_SESSION_SECONDS
        deadline = time.monotonic() + (interval if healthy else offline_interval)
        while time.monotonic() < deadline:
            time.sleep(1)
            age_spark_snapshot(host, state, interval)


def start_spark_pollers(config: dict[str, Any]) -> None:
    global _spark_hosts

    spark = config.get("spark") or {}
    hosts = spark.get("hosts")
    if not hosts:  # older configs named a single "host" string
        single = str(spark.get("host") or "").strip()
        hosts = [single] if single else []
    _spark_hosts = [str(entry).strip() for entry in hosts if str(entry).strip()]
    interval = max(2, int(spark.get("pollSeconds", 5)))
    offline_interval = max(interval, int(spark.get("offlinePollSeconds", 30)))
    # One thread per host: a Spark that drops off Tailscale stalls only its
    # own poll, never its sibling's.
    for host in _spark_hosts:
        with _spark_lock:
            _spark_snapshots[host] = {"ok": False, "host": host, "error": "Starting up"}
        threading.Thread(
            target=spark_poll_loop, args=(host, interval, offline_interval), daemon=True
        ).start()


def get_spark_snapshots() -> dict[str, Any]:
    with _spark_lock:
        return {
            "hosts": [dict(_spark_snapshots[h]) for h in _spark_hosts if h in _spark_snapshots]
        }


# Read-only Linux collection over the existing OpenSSH alias. Python is sent
# on stdin; no agent, package installation, or remote file is required.
HEADNODE_REMOTE_SCRIPT = r"""
import json, os
from pathlib import Path

def read(path):
    return Path(path).read_text().strip()

memory = {line.split(':')[0]: int(line.split()[1]) * 1024
          for line in read('/proc/meminfo').splitlines()}
disk = os.statvfs('/')
net = {}
for nic in Path('/sys/class/net').iterdir():
    if not (nic / 'device').exists():
        continue  # Only physical NICs: avoid counting Docker/Tailscale twice.
    try:
        net[nic.name] = [int(read(nic / 'statistics/rx_bytes')),
                         int(read(nic / 'statistics/tx_bytes'))]
    except OSError:
        pass
temperatures = []
for sensor in Path('/sys/class/hwmon').glob('hwmon*'):
    try:
        driver = read(sensor / 'name')
        if driver not in ('k10temp', 'coretemp'):
            continue
        for label in sensor.glob('temp*_label'):
            if read(label) == 'Tctl' or read(label).startswith('Package id'):
                temperatures.append(float(read(str(label).replace('_label', '_input'))) / 1000)
    except (OSError, ValueError):
        pass
print(json.dumps({
    'bootId': read('/proc/sys/kernel/random/boot_id'),
    'uptimeSeconds': float(read('/proc/uptime').split()[0]),
    'cpuTicks': [int(v) for v in read('/proc/stat').splitlines()[0].split()[1:9]],
    'cpuThreads': os.cpu_count(),
    'cpuTempC': max(temperatures) if temperatures else None,
    'memTotalBytes': memory['MemTotal'],
    'memAvailableBytes': memory['MemAvailable'],
    'diskTotalBytes': disk.f_blocks * disk.f_frsize,
    'diskUsedBytes': (disk.f_blocks - disk.f_bfree) * disk.f_frsize,
    'diskAvailableBytes': disk.f_bavail * disk.f_frsize,
    'net': net,
}))
"""

_headnode_lock = threading.Lock()
_headnode_snapshot: dict[str, Any] = {"ok": False, "configured": False, "host": ""}


def parse_headnode_sample(raw: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    total = raw["memTotalBytes"]
    available = raw["memAvailableBytes"]
    ticks = raw["cpuTicks"]
    disk_used, disk_available = raw["diskUsedBytes"], raw["diskAvailableBytes"]
    if not (0 <= available <= total and total > 0 and len(ticks) == 8
            and disk_used >= 0 and disk_available >= 0 and raw["diskTotalBytes"] > 0):
        raise ValueError("Incomplete system sample")
    cpu = down = up = None
    # Remote uptime provides elapsed time and boot ID detects rebooted counters.
    if previous and previous["bootId"] == raw["bootId"]:
        elapsed = raw["uptimeSeconds"] - previous["uptimeSeconds"]
        delta = [new - old for new, old in zip(ticks, previous["cpuTicks"])]
        if elapsed > 0 and min(delta) >= 0 and sum(delta) > 0:
            cpu = round((1 - (delta[3] + delta[4]) / sum(delta)) * 100, 1)
        if elapsed > 0 and raw["net"] and raw["net"].keys() == previous["net"].keys():
            diffs = [[pair[i] - previous["net"][name][i] for i in (0, 1)]
                     for name, pair in raw["net"].items()]
            if all(min(pair) >= 0 for pair in diffs):
                down, up = [round(sum(pair[i] for pair in diffs) * 8 / elapsed / 1e6, 1)
                            for i in (0, 1)]
    return {
        "cpuPercent": cpu, "cpuTempC": raw.get("cpuTempC"), "cpuThreads": raw["cpuThreads"],
        "memPercent": round((total - available) / total * 100, 1),
        "memUsedGb": round((total - available) / GIB, 1), "memTotalGb": round(total / GIB, 1),
        # Match df: reserved filesystem blocks are not available to ordinary users.
        "diskPercent": round(disk_used / (disk_used + disk_available) * 100, 1)
        if disk_used + disk_available else 0,
        "diskAvailableGb": round(disk_available / GIB),
        "netDownMbps": down, "netUpMbps": up,
        "uptimeSeconds": int(raw["uptimeSeconds"]),
    }


def fetch_headnode_snapshot(host: str, previous: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    snapshot: dict[str, Any] = {"ok": False, "configured": True, "host": host}
    try:
        output = subprocess.run(
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
             "-o", "StrictHostKeyChecking=yes", "--", host, "python3 -"],
            input=HEADNODE_REMOTE_SCRIPT, text=True, encoding="utf-8",
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=True,
            creationflags=CREATE_NO_WINDOW,
        ).stdout
        raw = json.loads(output)
        snapshot.update(parse_headnode_sample(raw, previous))
        snapshot.update(ok=True, updatedAt=datetime.now(timezone.utc).isoformat())
        return snapshot, raw
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
        snapshot["error"] = type(error).__name__
        return snapshot, None


def headnode_poll_loop(host: str, interval: int, offline_interval: int) -> None:
    global _headnode_snapshot
    previous = None
    while True:
        snapshot, previous = fetch_headnode_snapshot(host, previous)
        snapshot["staleAfterSeconds"] = max(30, interval * 3)
        with _headnode_lock:
            _headnode_snapshot = snapshot
        time.sleep(interval if snapshot["ok"] else offline_interval)


def start_headnode_poller(config: dict[str, Any]) -> None:
    global _headnode_snapshot
    settings = config.get("headnode") or {}
    host = str(settings.get("host") or "").strip()
    with _headnode_lock:
        _headnode_snapshot = {"ok": False, "configured": bool(host), "host": host, "error": "Starting up"}
    if host:
        interval = max(2, int(settings.get("pollSeconds", 5)))
        offline_interval = max(interval, int(settings.get("offlinePollSeconds", 30)))
        threading.Thread(target=headnode_poll_loop, args=(host, interval, offline_interval), daemon=True).start()


def get_headnode_snapshot() -> dict[str, Any]:
    with _headnode_lock:
        return dict(_headnode_snapshot)


T3_USAGE_CACHE_RELPATH = Path(".t3") / "userdata" / "usage-summary-cache-v1.json"
TOKEN_USAGE_REMOTE_SCRIPT = """import pathlib, sys
p = pathlib.Path.home() / '.t3' / 'userdata' / 'usage-summary-cache-v1.json'
if not p.is_file():
    sys.exit(3)
sys.stdout.write(p.read_text(encoding='utf-8'))
"""
TOKEN_USAGE_FIELDS = (
    "uncachedInputTokens",
    "cachedInputTokens",
    "cacheCreationTokens",
    "outputTokens",
)

_token_usage_lock = threading.Lock()
_token_usage_snapshot: dict[str, Any] = {
    "ok": False,
    "available": False,
    "days": 7,
    "totalTokens": None,
}


def _today_for_timezone(tz_name: str | None = None):
    if tz_name and ZoneInfo is not None:
        try:
            return datetime.now(ZoneInfo(tz_name)).date()
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            pass
    return datetime.now().astimezone().date()


def parse_t3_usage_summary(
    payload: Any,
    days: int = 7,
    today: Any | None = None,
) -> dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        raise ValueError("Invalid T3 usage summary payload")
    window_days = max(1, int(days))
    end_date = today if today is not None else _today_for_timezone()
    start_day = (end_date - timedelta(days=window_days - 1)).isoformat()
    end_day = end_date.isoformat()

    dedup: dict[tuple[str, str, str, str], int] = {}
    for entry in payload["entries"]:
        if not isinstance(entry, dict):
            continue
        summary = entry.get("summary")
        if not isinstance(summary, dict):
            continue
        buckets = summary.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            day = bucket.get("day")
            if (
                not isinstance(day, str)
                or len(day) != 10
                or day[4] != "-"
                or day[7] != "-"
                or not (start_day <= day <= end_day)
            ):
                continue
            totals = bucket.get("totals")
            if not isinstance(totals, dict):
                continue
            bucket_total = 0
            for field in TOKEN_USAGE_FIELDS:
                raw_val = totals.get(field)
                if raw_val is None or isinstance(raw_val, bool):
                    continue
                try:
                    val = int(raw_val)
                except (ValueError, TypeError):
                    continue
                if val > 0:
                    bucket_total += val
            key = (
                day,
                str(bucket.get("provider") or ""),
                str(bucket.get("model") or ""),
                str(bucket.get("sourcePath") or ""),
            )
            if bucket_total > dedup.get(key, -1):
                dedup[key] = bucket_total

    return {
        "totalTokens": sum(dedup.values()),
        "days": window_days,
        "windowStart": start_day,
        "windowEnd": end_day,
        "bucketCount": len(dedup),
    }


def _read_local_t3_usage_summary(
    days: int,
    today: Any,
    cache_path: Path | None = None,
) -> tuple[str, int | None]:
    path = cache_path if cache_path is not None else (Path.home() / T3_USAGE_CACHE_RELPATH)
    if not path.is_file():
        return "missing", None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        parsed = parse_t3_usage_summary(payload, days=days, today=today)
        return "ok", int(parsed["totalTokens"])
    except (OSError, ValueError, KeyError, TypeError):
        return "error", None


def _read_remote_t3_usage_summary(
    host: str,
    days: int,
    today: Any,
) -> tuple[str, int | None]:
    try:
        completed = subprocess.run(
            [
                "ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                "-o", "StrictHostKeyChecking=yes", "--", host, "python3 -",
            ],
            input=TOKEN_USAGE_REMOTE_SCRIPT,
            text=True,
            encoding="utf-8",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return "error", None

    if completed.returncode == 3:
        return "missing", None
    if completed.returncode != 0:
        return "error", None

    try:
        payload = json.loads(completed.stdout)
        parsed = parse_t3_usage_summary(payload, days=days, today=today)
        return "ok", int(parsed["totalTokens"])
    except (ValueError, KeyError, TypeError):
        return "error", None


def fetch_token_usage_snapshot(
    config: dict[str, Any],
    previous_remote: int | None = None,
    today: Any | None = None,
    local_cache_path: Path | None = None,
) -> tuple[dict[str, Any], int | None, bool]:
    token_cfg = config.get("tokens") or {}
    days = max(1, int(token_cfg.get("days", 7)))
    tz_name = str((config.get("location") or {}).get("timezone") or "").strip() or None
    end_date = today if today is not None else _today_for_timezone(tz_name)
    start_day = (end_date - timedelta(days=days - 1)).isoformat()
    end_day = end_date.isoformat()

    sources: dict[str, int] = {}
    had_error = False

    local_status, local_tokens = _read_local_t3_usage_summary(days, end_date, cache_path=local_cache_path)
    if local_status == "ok" and local_tokens is not None:
        sources["local"] = local_tokens
    elif local_status == "error":
        had_error = True

    headnode_host = str((config.get("headnode") or {}).get("host") or "").strip()
    next_previous_remote = previous_remote
    if headnode_host:
        remote_status, remote_tokens = _read_remote_t3_usage_summary(headnode_host, days, end_date)
        if remote_status == "ok" and remote_tokens is not None:
            sources["headnode"] = remote_tokens
            next_previous_remote = remote_tokens
        elif remote_status == "missing":
            next_previous_remote = None
        else:
            had_error = True
            if previous_remote is not None:
                sources["headnode"] = previous_remote
    else:
        next_previous_remote = None

    available = bool(sources)
    snapshot: dict[str, Any] = {
        "ok": available or not had_error,
        "available": available,
        "days": days,
        "totalTokens": sum(sources.values()) if available else None,
        "sources": sources,
        "windowStart": start_day,
        "windowEnd": end_day,
        "updatedAt": datetime.now(timezone.utc).isoformat(),
    }
    if had_error:
        snapshot["partial"] = available
    return snapshot, next_previous_remote, had_error


def token_usage_poll_loop(config: dict[str, Any], interval: int) -> None:
    global _token_usage_snapshot
    previous_remote: int | None = None
    retry_interval = min(interval, 120)
    while True:
        snapshot, previous_remote, had_error = fetch_token_usage_snapshot(
            config,
            previous_remote=previous_remote,
        )
        with _token_usage_lock:
            _token_usage_snapshot = snapshot
        time.sleep(retry_interval if had_error else interval)


def start_token_usage_poller(config: dict[str, Any]) -> None:
    global _token_usage_snapshot
    settings = config.get("tokens") or {}
    enabled = bool(settings.get("enabled", True))
    days = max(1, int(settings.get("days", 7)))
    if not enabled:
        with _token_usage_lock:
            _token_usage_snapshot = {
                "ok": True,
                "available": False,
                "enabled": False,
                "days": days,
                "totalTokens": None,
            }
        return
    interval = max(60, int(settings.get("pollSeconds", 1200)))
    with _token_usage_lock:
        _token_usage_snapshot = {
            "ok": False,
            "available": False,
            "days": days,
            "totalTokens": None,
            "error": "Starting up",
        }
    threading.Thread(
        target=token_usage_poll_loop,
        args=(config, interval),
        daemon=True,
    ).start()


def get_token_usage_snapshot() -> dict[str, Any]:
    with _token_usage_lock:
        return dict(_token_usage_snapshot)


def get_system_snapshot() -> dict[str, Any]:
    return {
        "cpuPercent": get_cpu_percent(),
        "cpuTempC": get_cpu_temperature_c(),
        "cpuPowerW": get_lhm_cpu_power_w(),
        "cpuPowerLimitW": CPU_PACKAGE_POWER_LIMIT_W,
        "nvmeTempC": get_lhm_nvme_temperature_c(),
        "ambientTempC": get_lhm_ambient_temperature_c(),
        **get_gpu_snapshot(),
        **get_memory_snapshot(),
        **get_network_snapshot(),
        "updatedAt": datetime.now(timezone.utc).isoformat(),
    }


def weather_label(code: int) -> str:
    if code == 0:
        return "Clear"
    if code in {1, 2}:
        return "Partly Cloudy"
    if code == 3:
        return "Overcast"
    if code in {45, 48}:
        return "Fog"
    if code in {51, 53, 55, 56, 57}:
        return "Drizzle"
    if code in {61, 63, 65, 66, 67, 80, 81, 82}:
        return "Rain"
    if code in {71, 73, 75, 77, 85, 86}:
        return "Snow"
    if code in {95, 96, 99}:
        return "Storm"
    return "Weather"


def get_weather_snapshot(config: dict[str, Any]) -> dict[str, Any]:
    global _weather_cache

    cache_seconds = int(config["weather"].get("cacheSeconds", 600))
    now = time.monotonic()
    if _weather_cache and now - _weather_cache[0] < cache_seconds:
        return _weather_cache[1]

    location = config["location"]
    params = {
        "latitude": location["latitude"],
        "longitude": location["longitude"],
        "current": "temperature_2m,weather_code,wind_speed_10m,is_day",
        "daily": "temperature_2m_max,temperature_2m_min,sunrise,sunset",
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "timezone": location["timezone"],
        "forecast_days": 1,
    }
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": "XeneonDashboard/1.0"})

    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            raw = json.loads(response.read().decode("utf-8"))

        # Central Valley reality: some weeks the AQI is the most important
        # number on the wall. Same provider, separate endpoint; a failure
        # here never blocks the weather itself.
        us_aqi = None
        try:
            aqi_params = {
                "latitude": location["latitude"],
                "longitude": location["longitude"],
                "current": "us_aqi",
                "timezone": location["timezone"],
            }
            aqi_url = "https://air-quality-api.open-meteo.com/v1/air-quality?" + urllib.parse.urlencode(aqi_params)
            aqi_request = urllib.request.Request(aqi_url, headers={"User-Agent": "XeneonDashboard/1.0"})
            with urllib.request.urlopen(aqi_request, timeout=6) as response:
                aqi_raw = json.loads(response.read().decode("utf-8"))
            aqi_value = (aqi_raw.get("current") or {}).get("us_aqi")
            if aqi_value is not None:
                us_aqi = round(float(aqi_value))
        except Exception:
            us_aqi = None

        current = raw.get("current", {})
        daily = raw.get("daily", {})
        code = int(current.get("weather_code", -1))
        snapshot = {
            "usAqi": us_aqi,
            "location": location["name"],
            "temperatureF": round(float(current.get("temperature_2m", 0))),
            "condition": weather_label(code),
            "weatherCode": code,
            "isDay": bool(current.get("is_day", 1)),
            "windMph": round(float(current.get("wind_speed_10m", 0))),
            "highF": round(float(daily.get("temperature_2m_max", [0])[0])),
            "lowF": round(float(daily.get("temperature_2m_min", [0])[0])),
            "sunrise": daily.get("sunrise", [""])[0],
            "sunset": daily.get("sunset", [""])[0],
            "fetchedAt": datetime.now(timezone.utc).isoformat(),
            "stale": False,
        }
        _weather_cache = (now, snapshot)
        return snapshot
    except Exception as error:
        if _weather_cache:
            stale = dict(_weather_cache[1])
            stale["stale"] = True
            stale["error"] = str(error)
            return stale
        return {
            "location": location["name"],
            "temperatureF": None,
            "condition": "Offline",
            "weatherCode": None,
            "isDay": True,
            "windMph": None,
            "highF": None,
            "lowF": None,
            "sunrise": "",
            "sunset": "",
            "fetchedAt": datetime.now(timezone.utc).isoformat(),
            "stale": True,
            "error": str(error),
        }


def get_vercel_snapshot(token: str, team_id: str) -> dict[str, Any]:
    vercel_data: dict[str, Any] = {"ok": False, "projects": []}
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": "XeneonDashboard/1.0",
    }

    try:
        projects_url = "https://api.vercel.com/v9/projects?" + urllib.parse.urlencode(
            {"teamId": team_id, "limit": "20"}
        )
        request = urllib.request.Request(projects_url, headers=headers)
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))

        projects: list[dict[str, Any]] = []
        for project in payload.get("projects") or []:
            project_id = project.get("id")
            name = project.get("name") or "unknown"
            if not project_id:
                continue

            status = "UNKNOWN"
            deployments_url = "https://api.vercel.com/v6/deployments?" + urllib.parse.urlencode(
                {
                    "projectId": project_id,
                    "target": "production",
                    "limit": "1",
                    "teamId": team_id,
                }
            )
            deployment_request = urllib.request.Request(deployments_url, headers=headers)
            try:
                with urllib.request.urlopen(deployment_request, timeout=10) as deployment_response:
                    deployment_payload = json.loads(deployment_response.read().decode("utf-8"))
                deployments = deployment_payload.get("deployments") or []
                if deployments:
                    latest = deployments[0]
                    status = str(
                        latest.get("state") or latest.get("readyState") or "UNKNOWN"
                    ).upper()
                else:
                    status = "NONE"
            except Exception:
                status = "UNKNOWN"

            projects.append({"name": name, "status": status, "platform": "vercel"})

        projects.sort(key=lambda item: str(item["name"]).lower())
        vercel_data = {"ok": True, "projects": projects}
    except urllib.error.HTTPError as error:
        vercel_data["error"] = f"HTTP {error.code}: {error.reason}"
    except urllib.error.URLError as error:
        vercel_data["error"] = f"Network: {error.reason}"
    except Exception as error:
        vercel_data["error"] = str(error)

    return vercel_data


def _github_commit_search_query(username: str, since_date: str) -> str:
    return f"committer:{username} committer-date:>={since_date}"


def _github_stale_or_error(error: str) -> dict[str, Any]:
    if _github_cache:
        return {**_github_cache[1], "stale": True}
    return {"ok": False, "commits": 0, "error": error}


def get_dev_snapshot() -> dict[str, Any]:
    global _dev_cache, _github_username, _github_cache, _github_retry_after
    now = time.monotonic()

    # Load quiet hours configuration
    config = load_config()
    qh = config.get("quiet_hours", {})
    is_quiet_hours = False
    start_str = "20:00"
    end_str = "05:00"

    if qh.get("enabled", True):
        start_str = qh.get("start", "20:00")
        end_str = qh.get("end", "05:00")
        try:
            start_h, start_m = map(int, start_str.split(":"))
            end_h, end_m = map(int, end_str.split(":"))
            
            from datetime import time as dt_time
            start_time = dt_time(start_h, start_m)
            end_time = dt_time(end_h, end_m)
            now_time = datetime.now().time()
            
            if start_time > end_time:
                # Overnights (e.g. 20:00 to 05:00)
                is_quiet_hours = (now_time >= start_time or now_time < end_time)
            else:
                # Same-day interval (e.g. 09:00 to 17:00)
                is_quiet_hours = (start_time <= now_time < end_time)
        except Exception:
            pass

    # Quiet Hours Logic: bypass fetching external APIs entirely
    if is_quiet_hours:
        if _dev_cache:
            # Return cached data but mark it quietHours
            snapshot = dict(_dev_cache[1])
            snapshot["quietHours"] = True
            snapshot["quietHoursRange"] = f"{start_str} - {end_str}"
            return snapshot
        else:
            # No cache exists (server just started), return placeholders
            err_msg = f"Quiet Hours ({start_str} - {end_str})"
            sentry_data = {"ok": False, "count": 0, "issues": [], "error": err_msg}
            railway_data = {"ok": False, "services": [], "error": err_msg}
            vercel_data = {"ok": False, "projects": [], "error": err_msg}
            github_data = {"ok": False, "commits": 0, "error": err_msg}
            return {
                "sentry": sentry_data,
                "railway": railway_data,
                "vercel": vercel_data,
                "github": github_data,
                "updatedAt": datetime.now(timezone.utc).isoformat(),
                "quietHours": True,
                "quietHoursRange": f"{start_str} - {end_str}"
            }

    # Cache for 30 seconds
    if _dev_cache and now - _dev_cache[0] < 30:
        return _dev_cache[1]

    sentry_token = (
        os.environ.get("SENTRY_AUTH_TOKEN")
        or os.environ.get("SENTRY_API_KEY")
        or os.environ.get("SENTRY_ORG_TOKEN")
    )
    sentry_org = os.environ.get("SENTRY_ORG")
    railway_token = os.environ.get("RAILWAY_API_TOKEN") or os.environ.get("RAILWAY_API_KEY")
    vercel_token = os.environ.get("VERCEL_ACCESS_TOKEN")
    vercel_team_id = os.environ.get("VERCEL_TEAM_ID")
    github_token = os.environ.get("GITHUB_PERSONAL_ACCESS_TOKEN") or os.environ.get("GITHUB_PAT") or os.environ.get("GITHUB_TOKEN")

    sentry_data = {"ok": False, "count": 0, "issues": []}
    railway_data = {"ok": False, "services": []}
    vercel_data = {"ok": False, "projects": []}
    github_data = {"ok": False, "commits": 0}

    # Fetch Sentry
    if sentry_token and sentry_org:
        params = {"query": "is:unresolved"}
        sentry_url = f"https://sentry.io/api/0/organizations/{sentry_org}/issues/?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            sentry_url,
            headers={
                "Authorization": f"Bearer {sentry_token}",
                "User-Agent": "XeneonDashboard/1.0"
            }
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                unresolved_issues = []
                if isinstance(data, list):
                    for issue in data:
                        # Double-check status to strictly show unresolved issues
                        status = issue.get("status")
                        if status != "unresolved":
                            continue
                        unresolved_issues.append(issue)
                
                issues = []
                for issue in unresolved_issues[:5]:  # Top 5 most recent unresolved
                    issues.append({
                        "id": issue.get("id"),
                        "shortId": issue.get("shortId"),
                        "title": issue.get("title"),
                        "level": issue.get("level"),
                        "permalink": issue.get("permalink")
                    })
                sentry_data = {
                    "ok": True,
                    "count": len(unresolved_issues),
                    "issues": issues
                }
        except urllib.error.HTTPError as he:
            sentry_data["error"] = f"HTTP {he.code}: {he.reason}"
        except urllib.error.URLError as ue:
            sentry_data["error"] = f"Network: {ue.reason}"
        except Exception as e:
            sentry_data["error"] = str(e)
    else:
        sentry_data["error"] = "Sentry credentials missing"

    # Fetch Railway
    if railway_token:
        query = """
        query {
          projects {
            edges {
              node {
                name
                services {
                  edges {
                    node {
                      name
                      serviceInstances {
                        edges {
                          node {
                            latestDeployment {
                              status
                            }
                          }
                        }
                      }
                    }
                  }
                }
              }
            }
          }
        }
        """
        req_data = json.dumps({"query": query}).encode("utf-8")
        req = urllib.request.Request(
            "https://backboard.railway.app/graphql/v2",
            data=req_data,
            headers={
                "Authorization": f"Bearer {railway_token}",
                "Content-Type": "application/json",
                "User-Agent": "XeneonDashboard/1.0"
            }
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                res_json = json.loads(resp.read().decode("utf-8"))
                projects = res_json.get("data", {}).get("projects", {}).get("edges", [])
                all_services = []
                for proj in projects:
                    proj_node = proj.get("node", {})
                    proj_name = proj_node.get("name") or "unknown"
                    services = proj_node.get("services", {}).get("edges", [])
                    for s in services:
                        s_node = s.get("node", {})
                        s_name = s_node.get("name")
                        inst_edges = s_node.get("serviceInstances", {}).get("edges", [])
                        status = "UNKNOWN"
                        if inst_edges:
                            latest = inst_edges[0].get("node", {}).get("latestDeployment")
                            if latest:
                                status = latest.get("status", "UNKNOWN")
                        all_services.append({
                            "name": s_name,
                            "project": proj_name,
                            "status": status,
                            "platform": "railway",
                        })

                all_services.sort(key=lambda s: (str(s["project"]).lower(), str(s["name"]).lower()))
                railway_data = {
                    "ok": True,
                    "services": all_services
                }
        except urllib.error.HTTPError as he:
            railway_data["error"] = f"HTTP {he.code}: {he.reason}"
        except urllib.error.URLError as ue:
            railway_data["error"] = f"Network: {ue.reason}"
        except Exception as e:
            railway_data["error"] = str(e)
    else:
        railway_data["error"] = "Railway credentials missing"

    if vercel_token and vercel_team_id:
        vercel_data = get_vercel_snapshot(vercel_token, vercel_team_id)
    else:
        vercel_data["error"] = "Vercel credentials missing"

    # Fetch GitHub
    if _github_cache and now - _github_cache[0] < GITHUB_CACHE_SECONDS:
        github_data = dict(_github_cache[1])
    elif now < _github_retry_after:
        if _github_cache:
            github_data = {**_github_cache[1], "stale": True}
        else:
            github_data["error"] = "GitHub temporarily throttled"
    elif github_token:
        try:
            if not _github_username:
                req = urllib.request.Request(
                    "https://api.github.com/user",
                    headers={
                        "Authorization": f"Bearer {github_token}",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28",
                        "User-Agent": "XeneonDashboard/1.0"
                    }
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    user_info = json.loads(resp.read().decode("utf-8"))
                    _github_username = user_info.get("login")
            
            if _github_username:
                since_date = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
                # Agent-authored commits can use unlinked author identities while
                # still being pushed by the authenticated GitHub account. The
                # committer qualifier matches the account that published them.
                query = _github_commit_search_query(_github_username, since_date)
                search_url = "https://api.github.com/search/commits?q=" + urllib.parse.quote(query)
                
                req = urllib.request.Request(
                    search_url,
                    headers={
                        "Authorization": f"Bearer {github_token}",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28",
                        "User-Agent": "XeneonDashboard/1.0"
                    }
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    search_res = json.loads(resp.read().decode("utf-8"))
                    if search_res.get("incomplete_results"):
                        _github_retry_after = now + 120
                        raise RuntimeError("GitHub search temporarily incomplete")
                    github_data = {
                        "ok": True,
                        "commits": search_res.get("total_count", 0),
                        "username": _github_username
                    }
                    _github_cache = (now, dict(github_data))
            else:
                github_data["error"] = "Could not resolve username"
        except urllib.error.HTTPError as he:
            if he.code == 403:
                retry_header = he.headers.get("Retry-After") if he.headers else None
                try:
                    retry_seconds = max(60, int(retry_header or 120))
                except ValueError:
                    retry_seconds = 120
                _github_retry_after = now + retry_seconds
            github_data = _github_stale_or_error(f"HTTP {he.code}: {he.reason}")
        except urllib.error.URLError as ue:
            github_data = _github_stale_or_error(f"Network: {ue.reason}")
        except Exception as e:
            github_data = _github_stale_or_error(str(e))
    else:
        github_data["error"] = "GitHub credentials missing"

    snapshot = {
        "sentry": sentry_data,
        "railway": railway_data,
        "vercel": vercel_data,
        "github": github_data,
        "updatedAt": datetime.now(timezone.utc).isoformat()
    }
    _dev_cache = (now, snapshot)
    return snapshot


def resolve_all_sentry_issues() -> dict[str, Any]:
    global _dev_cache

    sentry_token = (
        os.environ.get("SENTRY_AUTH_TOKEN")
        or os.environ.get("SENTRY_API_KEY")
        or os.environ.get("SENTRY_ORG_TOKEN")
    )
    sentry_org = os.environ.get("SENTRY_ORG")
    if not (sentry_token and sentry_org):
        return {"ok": False, "resolved": 0, "error": "Sentry credentials missing"}

    headers = {
        "Authorization": f"Bearer {sentry_token}",
        "Content-Type": "application/json",
        "User-Agent": "XeneonDashboard/1.0",
    }

    resolved = 0
    error: str | None = None
    try:
        # Resolve in rounds: list a page of unresolved ids, bulk-mutate them,
        # repeat until the org comes back clean. Hard cap keeps one button
        # press from hammering the API forever if something misbehaves.
        for _ in range(10):
            list_url = (
                f"https://sentry.io/api/0/organizations/{sentry_org}/issues/?"
                + urllib.parse.urlencode({"query": "is:unresolved", "limit": 100})
            )
            request = urllib.request.Request(list_url, headers=headers)
            with urllib.request.urlopen(request, timeout=10) as resp:
                issues = json.loads(resp.read().decode("utf-8"))

            ids = [
                str(issue.get("id"))
                for issue in issues
                if isinstance(issue, dict) and issue.get("id") and issue.get("status") == "unresolved"
            ]
            if not ids:
                break

            update_url = (
                f"https://sentry.io/api/0/organizations/{sentry_org}/issues/?"
                + urllib.parse.urlencode([("id", issue_id) for issue_id in ids])
            )
            body = json.dumps({"status": "resolved"}).encode("utf-8")
            request = urllib.request.Request(update_url, data=body, headers=headers, method="PUT")
            with urllib.request.urlopen(request, timeout=15) as resp:
                resp.read()
            resolved += len(ids)

            if len(ids) < 100:
                break
    except urllib.error.HTTPError as he:
        error = f"HTTP {he.code}: {he.reason}"
    except urllib.error.URLError as ue:
        error = f"Network: {ue.reason}"
    except Exception as e:
        error = str(e)

    # Bust the dev cache so the tile reflects the new state on next poll.
    _dev_cache = None

    if error:
        return {"ok": False, "resolved": resolved, "error": error}
    return {"ok": True, "resolved": resolved}


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "XeneonDashboard/1.0"

    def end_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        config = self.server.config  # type: ignore[attr-defined]

        if path == "/api/config":
            self.send_json(
                {
                    "location": config["location"],
                    "workday": config["workday"],
                }
            )
            return
        if path == "/api/system":
            self.send_json(get_system_snapshot())
            return
        if path == "/api/weather":
            self.send_json(get_weather_snapshot(config))
            return
        if path == "/api/dev":
            self.send_json(get_dev_snapshot())
            return
        if path == "/api/spark":
            self.send_json(get_spark_snapshots())
            return
        if path == "/api/headnode":
            self.send_json(get_headnode_snapshot())
            return
        if path == "/api/tokens":
            self.send_json(get_token_usage_snapshot())
            return
        self.serve_static(path)

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path == "/api/node/kill":
            if self.headers.get("X-Xeneon-Action") != "kill-node":
                self.send_json({"error": "Missing action header."}, status=403)
                return

            try:
                content_length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(content_length) if content_length else b"{}"
                payload = json.loads(body.decode("utf-8") or "{}")
                mode = str(payload.get("mode", "dev")).lower()
                if mode not in {"dev", "all"}:
                    self.send_json({"ok": False, "error": "Invalid kill mode."}, status=400)
                    return
                self.send_json(kill_node_processes(mode=mode))
            except Exception as error:
                self.send_json({"ok": False, "error": str(error)}, status=500)
            return

        if path == "/api/sentry/resolve":
            if self.headers.get("X-Xeneon-Action") != "resolve-sentry":
                self.send_json({"error": "Missing action header."}, status=403)
                return
            try:
                self.send_json(resolve_all_sentry_issues())
            except Exception as error:
                self.send_json({"ok": False, "error": str(error)}, status=500)
            return

        self.send_error(404, "Not found")

    def serve_static(self, path: str) -> None:
        relative = "index.html" if path == "/" else path.lstrip("/")
        target = (STATIC_DIR / relative).resolve()

        try:
            target.relative_to(STATIC_DIR.resolve())
        except ValueError:
            self.send_error(404, "Not found")
            return

        if not target.is_file():
            self.send_error(404, "Not found")
            return

        body = target.read_bytes()
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def is_loopback_bind_host(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
        return address.version == 4 and address.is_loopback
    except ValueError:
        return False


def main() -> None:
    load_dotenv()
    config = load_config()
    host = config["server"]["host"]
    port = int(config["server"]["port"])
    if not is_loopback_bind_host(str(host)):
        raise RuntimeError(
            "Refusing non-loopback bind. This dashboard exposes local process and "
            "provider actions; use 127.0.0.1 or localhost."
        )
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    server.config = config  # type: ignore[attr-defined]
    start_spark_pollers(config)
    start_headnode_poller(config)
    start_token_usage_poller(config)
    start_antec_display()
    print(f"XENEON dashboard running at http://{host}:{port}/")
    server.serve_forever()


if __name__ == "__main__":
    main()
