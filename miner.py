import argparse
import binascii
import ctypes
import glob
import hashlib
import http.client
import json
import multiprocessing
import os
import queue
import signal
import socket
import struct
import sys
import threading
import time
import warnings
from datetime import datetime
from multiprocessing import Process, Queue, RawArray, Value

import curses

# Reduce ESC key delay so navigation and ESC feel instant without jumps
os.environ.setdefault("ESCDELAY", "25")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
CONFIG_FILE = os.environ.get("MINER_CONFIG_FILE") or DEFAULT_CONFIG_FILE

# Active configuration globals (populated from config.json via load_config/apply_config)
WALLET_ADDRESS = ""
POOL_HOST = "solo.ckpool.org"
POOL_PORT = 3333
POOL_PASSWORD = "x"
SHARED_JOB_BYTES = 65536

TELEGRAM_BOT_TOKEN = ""
TELEGRAM_CHAT_ID = ""
TELEGRAM_PROXY = "127.0.0.1:7890"
REPORT_INTERVAL_SEC = 3600  # 1 hour
LOG_FILE = os.path.join(BASE_DIR, "miner_stats.log")
RUSTICL_ENABLE = "radeonsi"
ERROR_REPORT_COOLDOWN_SEC = 300
THERMAL_TG_COOLDOWN_SEC = 180
THERMAL_TG_ALERT = True

OPENCL_KERNEL = r"""
#define ROTR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))
#define BSWAP32(x) ((((x) & 0xff000000) >> 24) | (((x) & 0x00ff0000) >> 8) | \
                    (((x) & 0x0000ff00) << 8)  | (((x) & 0x000000ff) << 24))

__constant uint K[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
};

inline void sha256_transform(uint state[8], const uint block[16]) {
    uint w[64];
    for (int i = 0; i < 16; i++) w[i] = block[i];
    for (int i = 16; i < 64; i++) {
        uint s0 = ROTR(w[i-15], 7) ^ ROTR(w[i-15], 18) ^ (w[i-15] >> 3);
        uint s1 = ROTR(w[i-2], 17) ^ ROTR(w[i-2], 19) ^ (w[i-2] >> 10);
        w[i] = w[i-16] + s0 + w[i-7] + s1;
    }

    uint a = state[0], b = state[1], c = state[2], d = state[3];
    uint e = state[4], f = state[5], g = state[6], h = state[7];

    for (int i = 0; i < 64; i++) {
        uint S1 = ROTR(e, 6) ^ ROTR(e, 11) ^ ROTR(e, 25);
        uint ch = (e & f) ^ ((~e) & g);
        uint temp1 = h + S1 + ch + K[i] + w[i];
        uint S0 = ROTR(a, 2) ^ ROTR(a, 13) ^ ROTR(a, 22);
        uint maj = (a & b) ^ (a & c) ^ (b & c);
        uint temp2 = S0 + maj;

        h = g; g = f; f = e; e = d + temp1;
        d = c; c = b; b = a; a = temp1 + temp2;
    }

    state[0] += a; state[1] += b; state[2] += c; state[3] += d;
    state[4] += e; state[5] += f; state[6] += g; state[7] += h;
}

__kernel void btc_mine(
    __global const uint *midstate,
    __global const uint *tail_words,
    __global const uint *target_le,
    const uint start_nonce,
    __global uint *found_out
) {
    uint gid = get_global_id(0);
    uint nonce = start_nonce + gid;

    uint state[8];
    for (int i = 0; i < 8; i++) state[i] = midstate[i];

    uint block2[16] = {
        tail_words[0], tail_words[1], tail_words[2], BSWAP32(nonce),
        0x80000000, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 640
    };
    sha256_transform(state, block2);

    uint state2[8] = {
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
        0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19
    };
    uint block3[16] = {
        state[0], state[1], state[2], state[3],
        state[4], state[5], state[6], state[7],
        0x80000000, 0, 0, 0, 0, 0, 0, 256
    };
    sha256_transform(state2, block3);

    for (int i = 7; i >= 0; i--) {
        uint h_word = BSWAP32(state2[i]);
        uint t_word = target_le[i];
        if (h_word < t_word) {
            if (atomic_cmpxchg(&found_out[0], 0, 1) == 0) {
                found_out[1] = nonce;
            }
            return;
        } else if (h_word > t_word) {
            return;
        }
    }
}
"""

_SHA256_IV = (
    0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
    0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
)
_SHA256_K = (
    0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5, 0x3956C25B, 0x59F111F1, 0x923F82A4, 0xAB1C5ED5,
    0xD807AA98, 0x12835B01, 0x243185BE, 0x550C7DC3, 0x72BE5D74, 0x80DEB1FE, 0x9BDC06A7, 0xC19BF174,
    0xE49B69C1, 0xEFBE4786, 0x0FC19DC6, 0x240CA1CC, 0x2DE92C6F, 0x4A7484AA, 0x5CB0A9DC, 0x76F988DA,
    0x983E5152, 0xA831C66D, 0xB00327C8, 0xBF597FC7, 0xC6E00BF3, 0xD5A79147, 0x06CA6351, 0x14292967,
    0x27B70A85, 0x2E1B2138, 0x4D2C6DFC, 0x53380D13, 0x650A7354, 0x766A0ABB, 0x81C2C92E, 0x92722C85,
    0xA2BFE8A1, 0xA81A664B, 0xC24B8B70, 0xC76C51A3, 0xD192E819, 0xD6990624, 0xF40E3585, 0x106AA070,
    0x19A4C116, 0x1E376C08, 0x2748774C, 0x34B0BCB5, 0x391C0CB3, 0x4ED8AA4A, 0x5B9CCA4F, 0x682E6FF3,
    0x748F82EE, 0x78A5636F, 0x84C87814, 0x8CC70208, 0x90BEFFFA, 0xA4506CEB, 0xBEF9A3F7, 0xC67178F2,
)


def compute_sha256_midstate(first_64_bytes: bytes) -> tuple:
    """Compute SHA-256 compression state after the first 64-byte header block."""
    w = list(struct.unpack(">16I", first_64_bytes)) + [0] * 48
    rotr = lambda x, n: ((x >> n) | (x << (32 - n))) & 0xFFFFFFFF
    for i in range(16, 64):
        s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3)
        s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10)
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) & 0xFFFFFFFF

    a, b, c, d, e, f, g, h = _SHA256_IV
    for i in range(64):
        s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)
        ch = (e & f) ^ ((~e) & g)
        t1 = (h + s1 + ch + _SHA256_K[i] + w[i]) & 0xFFFFFFFF
        s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)
        maj = (a & b) ^ (a & c) ^ (b & c)
        t2 = (s0 + maj) & 0xFFFFFFFF
        h, g, f, e, d, c, b, a = g, f, e, (d + t1) & 0xFFFFFFFF, c, b, a, (t1 + t2) & 0xFFFFFFFF

    return tuple((s + v) & 0xFFFFFFFF for s, v in zip(_SHA256_IV, (a, b, c, d, e, f, g, h)))


# ==========================================
# AMD GPU HARDWARE CONTROL (UBUNTU SYSFS)
# ==========================================
_CACHED_HWMON = None
_HWMON_CHECKED = False


def find_amd_hwmon():
    global _CACHED_HWMON, _HWMON_CHECKED
    if _HWMON_CHECKED and (_CACHED_HWMON is None or os.path.isdir(_CACHED_HWMON)):
        return _CACHED_HWMON
    _HWMON_CHECKED = True
    for path in glob.glob("/sys/class/drm/card*/device/hwmon/hwmon*"):
        name_file = os.path.join(path, "name")
        if os.path.exists(name_file):
            try:
                with open(name_file, "r") as f:
                    if "amdgpu" in f.read().strip().lower():
                        _CACHED_HWMON = path
                        return path
            except Exception:
                pass
    _CACHED_HWMON = None
    return None


FAN_PRESETS = {
    0: "AUTO",
    35: "QUIET (35%)",
    55: "MEDIUM (55%)",
    90: "FULL (90%)",
}


def parse_fan_value(val) -> int:
    if isinstance(val, int):
        return 0 if val <= 0 else max(20, min(100, val))
    s = str(val).strip().lower().rstrip("%")
    if s == "auto":
        return 0
    if s == "quiet":
        return 35
    if s in ("medium", "med", "cool"):
        return 55
    if s == "full":
        return 90
    try:
        num = int(s)
        return 0 if num <= 0 else max(20, min(100, num))
    except ValueError:
        return 0


def get_fan_label(fan_val) -> str:
    pct = parse_fan_value(fan_val)
    return FAN_PRESETS.get(pct, f"{pct}%")


def step_fan_percent(pct: int, delta: int) -> int:
    cur = parse_fan_value(pct)
    if delta > 0:
        return 20 if cur == 0 else min(100, cur + delta)
    if delta < 0:
        return 0 if cur <= 20 else max(20, cur + delta)
    return cur


# ==========================================
# CONFIGURATION FILE (config.json) & SETUP
# ==========================================
_CONFIG_LOCK = threading.Lock()


def get_default_config() -> dict:
    max_cpus = max(1, multiprocessing.cpu_count())
    return {
        "wallet_address": "",
        "pool_host": "solo.ckpool.org",
        "pool_port": 3333,
        "pool_password": "x",
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "telegram_proxy": "127.0.0.1:7890",
        "report_interval_sec": 3600,
        "log_file": "miner_stats.log",
        "mode": "gpu",
        "cpu_threads": max(1, max_cpus - 1),
        "cpu_limit_pct": 100,
        "gpu_power": 22,
        "gpu_limit_pct": 100,
        "fan_percent": 0,
        "temp_max": 80,
        "temp_cool": 60,
        "rusticl_enable": "radeonsi",
        "shared_job_bytes": 65536,
        "error_report_cooldown_sec": 300,
        "thermal_tg_cooldown_sec": 180,
        "thermal_tg_alert": True,
    }


def _parse_bool(val, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("true", "1", "yes", "on", "y"):
        return True
    if s in ("false", "0", "no", "off", "n"):
        return False
    return default


def _clamp_int(val, default: int, lo: int, hi: int) -> int:
    try:
        num = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def normalize_config(raw: dict | None) -> dict:
    defaults = get_default_config()
    src = raw if isinstance(raw, dict) else {}
    max_cpus = max(1, multiprocessing.cpu_count())

    mode = str(src.get("mode", defaults["mode"])).strip().lower()
    if mode not in ("gpu", "cpu", "both"):
        mode = defaults["mode"]

    temp_max = _clamp_int(src.get("temp_max", defaults["temp_max"]), defaults["temp_max"], 55, 95)
    temp_cool = _clamp_int(src.get("temp_cool", defaults["temp_cool"]), defaults["temp_cool"], 35, temp_max - 5)

    pool_host = str(src.get("pool_host", defaults["pool_host"])).strip() or defaults["pool_host"]
    pool_port = _clamp_int(src.get("pool_port", defaults["pool_port"]), defaults["pool_port"], 1, 65535)
    pool_password = defaults["pool_password"] if "pool_password" not in src else str(src.get("pool_password"))

    log_file = str(src.get("log_file", defaults["log_file"])).strip() or defaults["log_file"]

    return {
        "wallet_address": str(src.get("wallet_address", defaults["wallet_address"])).strip(),
        "pool_host": pool_host,
        "pool_port": pool_port,
        "pool_password": pool_password,
        "telegram_bot_token": str(src.get("telegram_bot_token", defaults["telegram_bot_token"])).strip(),
        "telegram_chat_id": str(src.get("telegram_chat_id", defaults["telegram_chat_id"])).strip(),
        "telegram_proxy": str(src.get("telegram_proxy", defaults["telegram_proxy"])).strip(),
        "report_interval_sec": _clamp_int(
            src.get("report_interval_sec", defaults["report_interval_sec"]), defaults["report_interval_sec"], 10, 86400 * 30
        ),
        "log_file": log_file,
        "mode": mode,
        "cpu_threads": _clamp_int(src.get("cpu_threads", defaults["cpu_threads"]), defaults["cpu_threads"], 1, max_cpus),
        "cpu_limit_pct": _clamp_int(src.get("cpu_limit_pct", defaults["cpu_limit_pct"]), defaults["cpu_limit_pct"], 10, 100),
        "gpu_power": _clamp_int(src.get("gpu_power", defaults["gpu_power"]), defaults["gpu_power"], 16, 26),
        "gpu_limit_pct": _clamp_int(src.get("gpu_limit_pct", defaults["gpu_limit_pct"]), defaults["gpu_limit_pct"], 10, 100),
        "fan_percent": parse_fan_value(src.get("fan_percent", defaults["fan_percent"])),
        "temp_max": temp_max,
        "temp_cool": temp_cool,
        "rusticl_enable": str(src.get("rusticl_enable", defaults["rusticl_enable"])).strip(),
        "shared_job_bytes": _clamp_int(
            src.get("shared_job_bytes", defaults["shared_job_bytes"]), defaults["shared_job_bytes"], 4096, 1048576
        ),
        "error_report_cooldown_sec": _clamp_int(
            src.get("error_report_cooldown_sec", defaults["error_report_cooldown_sec"]), defaults["error_report_cooldown_sec"], 0, 86400
        ),
        "thermal_tg_cooldown_sec": _clamp_int(
            src.get("thermal_tg_cooldown_sec", defaults["thermal_tg_cooldown_sec"]), defaults["thermal_tg_cooldown_sec"], 0, 86400
        ),
        "thermal_tg_alert": _parse_bool(src.get("thermal_tg_alert", defaults["thermal_tg_alert"]), defaults["thermal_tg_alert"]),
    }


CONFIG = normalize_config(None)


def apply_config(cfg: dict) -> dict:
    global CONFIG, WALLET_ADDRESS, POOL_HOST, POOL_PORT, POOL_PASSWORD, SHARED_JOB_BYTES
    global TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_PROXY, REPORT_INTERVAL_SEC, LOG_FILE
    global RUSTICL_ENABLE, ERROR_REPORT_COOLDOWN_SEC, THERMAL_TG_COOLDOWN_SEC, THERMAL_TG_ALERT

    normalized = normalize_config(cfg)
    CONFIG = normalized
    WALLET_ADDRESS = normalized["wallet_address"]
    POOL_HOST = normalized["pool_host"]
    POOL_PORT = normalized["pool_port"]
    POOL_PASSWORD = normalized["pool_password"]
    SHARED_JOB_BYTES = normalized["shared_job_bytes"]
    TELEGRAM_BOT_TOKEN = normalized["telegram_bot_token"]
    TELEGRAM_CHAT_ID = normalized["telegram_chat_id"]
    TELEGRAM_PROXY = normalized["telegram_proxy"]
    REPORT_INTERVAL_SEC = normalized["report_interval_sec"]
    log_path = normalized["log_file"]
    LOG_FILE = log_path if os.path.isabs(log_path) else os.path.join(BASE_DIR, log_path)
    RUSTICL_ENABLE = normalized["rusticl_enable"]
    ERROR_REPORT_COOLDOWN_SEC = normalized["error_report_cooldown_sec"]
    THERMAL_TG_COOLDOWN_SEC = normalized["thermal_tg_cooldown_sec"]
    THERMAL_TG_ALERT = normalized["thermal_tg_alert"]
    return normalized


def load_config(path: str | None = None) -> tuple[dict, bool]:
    cfg_path = path or CONFIG_FILE
    if not os.path.exists(cfg_path):
        return apply_config(get_default_config()), False
    with open(cfg_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise ValueError("config.json must contain a JSON object")
    return apply_config(raw), True


def save_config(cfg: dict, path: str | None = None) -> dict:
    cfg_path = path or CONFIG_FILE
    normalized = apply_config(cfg)
    parent = os.path.dirname(os.path.abspath(cfg_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{cfg_path}.tmp.{os.getpid()}"
    with _CONFIG_LOCK:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(normalized, f, indent=2, ensure_ascii=False)
            f.write("\n")
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, cfg_path)
    return normalized


# Load config at import time if it exists (safe for spawned multiprocessing workers)
try:
    if os.path.exists(CONFIG_FILE):
        load_config(CONFIG_FILE)
except Exception:
    pass


def set_gpu_fan_percent(percent: int) -> str:
    """percent == 0 means Auto mode. 20..100 means manual fan speed."""
    hwmon = find_amd_hwmon()
    if not hwmon:
        return "AMD hwmon not found"

    pwm_enable = os.path.join(hwmon, "pwm1_enable")
    pwm_file = os.path.join(hwmon, "pwm1")

    try:
        pct = parse_fan_value(percent)
        if pct == 0:
            with open(pwm_enable, "w") as f:
                f.write("2")
            return "Fan: AUTO"
        pwm_val = int(pct * 255 / 100)
        with open(pwm_enable, "w") as f:
            f.write("1")
        with open(pwm_file, "w") as f:
            f.write(str(pwm_val))
        return f"Fan: {get_fan_label(pct)}"
    except PermissionError:
        return "Run with sudo for fan control"
    except Exception as e:
        return f"Fan err: {str(e)[:28]}"


def get_gpu_temp_c():
    hwmon = find_amd_hwmon()
    if not hwmon:
        return None
    try:
        with open(os.path.join(hwmon, "temp1_input"), "r") as f:
            return int(f.read().strip()) // 1000
    except Exception:
        return None


def get_gpu_sensors():
    hwmon = find_amd_hwmon()
    if not hwmon:
        return "N/A", "N/A"
    t = get_gpu_temp_c()
    temp_str = f"{t}C" if t is not None else "N/A"
    fan_str = "N/A"
    try:
        with open(os.path.join(hwmon, "pwm1"), "r") as f:
            pwm = int(f.read().strip())
            fan_str = f"{int(round(pwm * 100 / 255))}%"
    except Exception:
        pass
    return temp_str, fan_str


def get_gpu_detailed():
    """Return (edge_temp, junction_temp, fan_pct, power_w) strings."""
    hwmon = find_amd_hwmon()
    if not hwmon:
        return "N/A", "N/A", "N/A", "N/A"
    edge, fan_str = get_gpu_sensors()
    junc, pwr_str = "N/A", "N/A"
    try:
        with open(os.path.join(hwmon, "temp2_input"), "r") as f:
            junc = f"{int(f.read().strip()) // 1000}C"
    except Exception:
        pass
    try:
        with open(os.path.join(hwmon, "power1_average"), "r") as f:
            pwr_str = f"{int(f.read().strip()) / 1_000_000:.0f}W"
    except Exception:
        pass
    return edge, junc, fan_str, pwr_str


_CACHED_CPU_TEMP_PATH = None
_CPU_TEMP_CHECKED = False


def find_cpu_temp_file():
    global _CACHED_CPU_TEMP_PATH, _CPU_TEMP_CHECKED
    if _CPU_TEMP_CHECKED and (_CACHED_CPU_TEMP_PATH is None or os.path.exists(_CACHED_CPU_TEMP_PATH)):
        return _CACHED_CPU_TEMP_PATH
    _CPU_TEMP_CHECKED = True

    for hw in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            with open(os.path.join(hw, "name"), "r") as f:
                name = f.read().strip().lower()
            if name in ("coretemp", "k10temp", "zenpower", "cpu_thermal"):
                cand = os.path.join(hw, "temp1_input")
                if os.path.exists(cand):
                    _CACHED_CPU_TEMP_PATH = cand
                    return cand
        except Exception:
            pass

    for tz in glob.glob("/sys/class/thermal/thermal_zone*"):
        try:
            with open(os.path.join(tz, "type"), "r") as f:
                tname = f.read().strip().lower()
            if "pkg" in tname or "cpu" in tname or "tctl" in tname:
                cand = os.path.join(tz, "temp")
                if os.path.exists(cand):
                    _CACHED_CPU_TEMP_PATH = cand
                    return cand
        except Exception:
            pass

    _CACHED_CPU_TEMP_PATH = None
    return None


def get_cpu_temp_c():
    path = find_cpu_temp_file()
    if not path:
        return None
    try:
        with open(path, "r") as f:
            return int(f.read().strip()) // 1000
    except Exception:
        return None


def get_cpu_temp():
    t = get_cpu_temp_c()
    return f"{t}C" if t is not None else "N/A"


class CpuUsageSampler:
    def __init__(self):
        self._prev = self._read_stat()

    @staticmethod
    def _read_stat():
        try:
            with open("/proc/stat", "r") as f:
                parts = f.readline().split()
            vals = [int(x) for x in parts[1:]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            total = sum(vals)
            return total, idle
        except Exception:
            return None

    def sample(self):
        cur = self._read_stat()
        if not cur or not self._prev:
            self._prev = cur
            return None
        dt = cur[0] - self._prev[0]
        di = cur[1] - self._prev[1]
        self._prev = cur
        if dt <= 0:
            return None
        return max(0.0, min(100.0, (1.0 - di / dt) * 100.0))


def get_ram_usage():
    """Return (used_gb, total_gb, pct) from /proc/meminfo."""
    try:
        total_kb = avail_kb = 0
        with open("/proc/meminfo", "r") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
                if total_kb and avail_kb:
                    break
        if total_kb <= 0:
            return 0.0, 0.0, 0.0
        used_kb = max(0, total_kb - avail_kb)
        gb = 1024.0 * 1024.0
        return used_kb / gb, total_kb / gb, (used_kb / total_kb) * 100.0
    except Exception:
        return 0.0, 0.0, 0.0


def format_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    days, rem = divmod(sec, 86400)
    hrs, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{hrs:02d}:{mins:02d}:{secs:02d}"


def append_miner_log(message: str):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {message}\n")
    except Exception:
        pass


class _TgHTTPSPool:
    """Persistent Keep-Alive HTTPS connections for fast Telegram Bot API calls."""

    def __init__(self):
        self._conns = {}
        self._locks = {
            "poll": threading.Lock(),
            "send": threading.Lock(),
            "ack": threading.Lock(),
        }
        self._use_proxy = False

    @staticmethod
    def _get_proxy_host_port():
        for key in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"):
            val = os.environ.get(key, "").strip()
            if val:
                val = val.replace("http://", "").replace("https://", "").rstrip("/")
                if ":" in val:
                    h, p = val.split(":", 1)
                    try:
                        return h, int(p)
                    except ValueError:
                        pass
        cfg_proxy = (TELEGRAM_PROXY or "").strip()
        if cfg_proxy:
            cfg_proxy = cfg_proxy.replace("http://", "").replace("https://", "").rstrip("/")
            if ":" in cfg_proxy:
                h, p = cfg_proxy.split(":", 1)
                try:
                    return h, int(p)
                except ValueError:
                    pass
        return None, None

    def reset(self):
        for channel in ("poll", "send", "ack"):
            lock = self._locks.setdefault(channel, threading.Lock())
            with lock:
                self._close_conn(channel)
        self._use_proxy = False

    def _new_conn(self, timeout: int, use_proxy: bool):
        if use_proxy:
            ph, pp = self._get_proxy_host_port()
            if not ph or not pp:
                raise RuntimeError("No proxy configured")
            conn = http.client.HTTPSConnection(ph, pp, timeout=timeout)
            conn.set_tunnel("api.telegram.org", 443)
            return conn
        return http.client.HTTPSConnection("api.telegram.org", 443, timeout=timeout)

    def _close_conn(self, channel: str):
        conn = self._conns.pop(channel, None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def post(self, method: str, payload: bytes, timeout: int = 10, channel: str = "send"):
        lock = self._locks.setdefault(channel, threading.Lock())
        path = f"/bot{TELEGRAM_BOT_TOKEN}/{method}"
        headers = {
            "Content-Type": "application/json",
            "Connection": "keep-alive",
            "Content-Length": str(len(payload)),
        }
        with lock:
            last_err = None
            has_proxy = self._get_proxy_host_port()[0] is not None
            if has_proxy:
                routes = (True, False) if self._use_proxy else (False, True)
            else:
                routes = (False,)
            for use_proxy in routes:
                for attempt in range(2):
                    conn = self._conns.get(channel)
                    if conn is None or getattr(conn, "_via_proxy", None) != use_proxy:
                        self._close_conn(channel)
                        conn = self._new_conn(timeout, use_proxy)
                        conn._via_proxy = use_proxy
                        self._conns[channel] = conn
                    else:
                        conn.timeout = timeout
                        if conn.sock is not None:
                            conn.sock.settimeout(timeout)
                    try:
                        conn.request("POST", path, body=payload, headers=headers)
                        resp = conn.getresponse()
                        raw = resp.read()
                        body = json.loads(raw.decode("utf-8", errors="replace"))
                        self._use_proxy = use_proxy
                        return bool(body.get("ok")), body
                    except Exception as e:
                        last_err = e
                        self._close_conn(channel)
                        if attempt == 0 and isinstance(e, (http.client.HTTPException, BrokenPipeError, ConnectionResetError)):
                            continue
                        break
            return False, {"description": str(last_err)}


_TG_HTTP = _TgHTTPSPool()


def tg_api_call(method: str, params: dict | None = None, timeout: int = 10, channel: str = "send"):
    if not TELEGRAM_BOT_TOKEN:
        return False, {"description": "No bot token"}
    payload = json.dumps(params or {}, separators=(",", ":")).encode("utf-8")
    return _TG_HTTP.post(method, payload, timeout=timeout, channel=channel)


def send_telegram_message(text: str, reply_markup: dict | None = None):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return False, "TG not configured"
    params = {"chat_id": TELEGRAM_CHAT_ID, "text": text}
    if reply_markup is not None:
        params["reply_markup"] = reply_markup
    ok, body = tg_api_call("sendMessage", params, timeout=10, channel="send")
    if ok:
        return True, f"TG OK ({datetime.now().strftime('%H:%M')})"
    return False, f"TG Err: {str(body.get('description', 'fail'))[:22]}"


# ==========================================
# SAFE EXTRA-APPS CLEANUP (LINUX /proc)
# ==========================================
_PROTECTED_COMMS = {
    "systemd", "(sd-pam)", "init",
    "dbus-daemon", "dbus-broker", "dbus-broker-launch",
    "at-spi-bus-launcher", "at-spi2-registryd", "dconf-service",
    "pipewire", "pipewire-pulse", "wireplumber", "pulseaudio",
    "gnome-shell", "gnome-shell-calendar-server",
    "gnome-keyring-daemon", "gcr-ssh-agent", "ssh-agent",
    "gnome-remote-desktop-daemon", "mpris-proxy", "snapd-desktop-integration",
    "kwin_wayland", "kwin_x11", "plasmashell", "xfwm4", "xfce4-session",
    "sway", "hyprland", "wayfire", "i3", "openbox", "mutter",
    "xorg", "xwayland", "snapd", "networkmanager", "nm-applet",
    "polkitd", "polkit-gnome-authentication-agent-1",
    "evolution-source-registry", "evolution-alarm-notify",
    "goa-daemon", "goa-identity-service", "obexd",
    # Terminals, shells, multiplexers, remote login
    "bash", "zsh", "fish", "sh", "dash", "tmux", "screen",
    "sshd", "sudo", "su", "login",
    "ptyxis", "ptyxis-agent", "gnome-terminal", "gnome-terminal-server",
    "kgx", "konsole", "kitty", "alacritty", "wezterm", "wezterm-gui",
    "tilix", "xterm", "urxvt", "terminator",
}

_PROTECTED_COMMS_15 = {p[:15] for p in _PROTECTED_COMMS} | _PROTECTED_COMMS

_PROTECTED_PREFIXES = (
    "systemd", "gsd-", "gvfs", "xdg-", "ibus", "at-spi",
    "gnome-session", "gdm-", "fcitx", "polkit",
)

_KNOWN_EXTRA_APPS = {
    "chrome", "chromium", "chromium-browser", "firefox", "firefox-esr",
    "brave", "brave-browser", "opera", "vivaldi", "vivaldi-bin", "msedge",
    "discord", "telegram-desktop", "telegram", "slack", "zoom", "teams",
    "spotify", "vlc", "mpv", "obs", "steam", "lutris", "heroic",
    "nautilus", "dolphin", "thunar", "nemo", "pcmanfm",
    "gnome-software", "snap-store", "update-notifier", "gnome-control-center",
    "libreoffice", "soffice.bin", "gimp", "inkscape", "blender",
    "thunderbird", "qbittorrent", "transmission-gtk", "transmission-qt",
    "localsearch-3", "tracker-miner-fs-3",
    "code", "antigravity", "cursor", "zed",
}


def _read_proc_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read()
    except Exception:
        return ""


def _parse_proc_stat(pid: int):
    raw = _read_proc_text(f"/proc/{pid}/stat")
    if not raw:
        return None
    lpar = raw.find("(")
    rpar = raw.rfind(")")
    if lpar == -1 or rpar == -1:
        return None
    comm = raw[lpar + 1 : rpar]
    rest = raw[rpar + 2 :].split()
    if len(rest) < 2:
        return None
    try:
        ppid = int(rest[1])
    except ValueError:
        return None
    return comm, ppid


def _get_proc_uid_and_rss_kb(pid: int):
    uid = None
    rss_kb = 0
    for line in _read_proc_text(f"/proc/{pid}/status").splitlines():
        if line.startswith("Uid:"):
            parts = line.split()
            if len(parts) >= 2:
                uid = int(parts[1])
        elif line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    rss_kb = int(parts[1])
                except ValueError:
                    pass
    return uid, rss_kb


def _friendly_app_name(comm: str, cgroup: str) -> str:
    for line in cgroup.splitlines():
        if "app.slice/" in line:
            unit = line.rsplit("/", 1)[-1]
            if unit.startswith("snap."):
                parts = unit.split(".")
                if len(parts) >= 2:
                    return parts[1]
            if unit.startswith("app-gnome-"):
                name = unit[len("app-gnome-") :].rsplit("-", 1)[0]
                return name.replace("\\x2d", "-")
            if unit.startswith("app-"):
                return unit[4:].rsplit("-", 1)[0].replace("\\x2d", "-")
    return comm


def _collect_protected_pids(proc_info: dict, extra_protected_pids=None):
    # Only walk descendants from the miner itself (and any explicit worker PIDs)
    protected = {os.getpid()}
    if extra_protected_pids:
        protected.update(extra_protected_pids)

    changed = True
    while changed:
        changed = False
        for pid, info in proc_info.items():
            if pid not in protected and info["ppid"] in protected:
                protected.add(pid)
                changed = True

    # Walk up ancestors to protect our shell / terminal / IDE, stopping before systemd/gnome-shell
    cur = os.getpid()
    seen = set()
    while cur > 1 and cur not in seen:
        seen.add(cur)
        info = proc_info.get(cur)
        if not info:
            break
        if info["comm"].lower() in ("systemd", "init", "(sd-pam)", "gnome-shell"):
            protected.add(cur)
            break
        protected.add(cur)
        cur = info["ppid"]

    protected_app_scopes = set()
    for pid in protected:
        info = proc_info.get(pid)
        if not info:
            continue
        for line in info["cgroup"].splitlines():
            if "app.slice/" in line:
                protected_app_scopes.add(line.rsplit("/", 1)[-1])

    return protected, protected_app_scopes


def scan_extra_apps(extra_protected_pids=None):
    """Return list of dicts: [{'app': str, 'pids': [int], 'ram_mb': float}, ...]"""
    target_uid = int(os.environ.get("SUDO_UID") or os.getuid())
    proc_info = {}

    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        parsed = _parse_proc_stat(pid)
        if not parsed:
            continue
        comm, ppid = parsed
        uid, rss_kb = _get_proc_uid_and_rss_kb(pid)
        if uid != target_uid:
            continue
        cmdline = _read_proc_text(f"/proc/{pid}/cmdline").replace("\x00", " ").strip()
        cgroup = _read_proc_text(f"/proc/{pid}/cgroup")
        proc_info[pid] = {
            "comm": comm,
            "ppid": ppid,
            "rss_kb": rss_kb,
            "cmdline": cmdline,
            "cgroup": cgroup,
        }

    protected_pids, protected_scopes = _collect_protected_pids(proc_info, extra_protected_pids)
    grouped = {}

    for pid, info in proc_info.items():
        if pid in protected_pids:
            continue
        comm = info["comm"]
        comm_l = comm.lower()
        cmd_l = info["cmdline"].lower()
        exe_base = os.path.basename(cmd_l.split()[0]) if cmd_l else ""
        cg = info["cgroup"]

        if "miner.py" in cmd_l:
            continue
        if (
            comm_l in _PROTECTED_COMMS_15
            or exe_base in _PROTECTED_COMMS
            or comm_l.startswith(_PROTECTED_PREFIXES)
            or exe_base.startswith(_PROTECTED_PREFIXES)
        ):
            continue
        if comm_l == "gjs" and "gnome-shell" in cmd_l:
            continue

        # Check if inside a protected app.slice scope (e.g. IDE hosting our terminal)
        app_scope = None
        for line in cg.splitlines():
            if "app.slice/" in line:
                app_scope = line.rsplit("/", 1)[-1]
                break
        if app_scope and app_scope in protected_scopes:
            continue
        if app_scope and (app_scope.startswith("ptyxis-spawn-") or "snapd-desktop-integration" in app_scope):
            continue

        in_app_slice = app_scope is not None
        is_known_app = comm_l in _KNOWN_EXTRA_APPS or exe_base in _KNOWN_EXTRA_APPS
        is_libexec_daemon = cmd_l.startswith("/usr/libexec/") or cmd_l.startswith("/usr/lib/systemd/")

        if (in_app_slice and not is_libexec_daemon) or is_known_app:
            app_name = _friendly_app_name(comm, cg)
            bucket = grouped.setdefault(app_name, {"app": app_name, "pids": [], "ram_mb": 0.0})
            bucket["pids"].append(pid)
            bucket["ram_mb"] += info["rss_kb"] / 1024.0

    apps = sorted(grouped.values(), key=lambda x: (-x["ram_mb"], x["app"].lower()))
    return apps


def kill_extra_apps(apps_list):
    """Gracefully SIGTERM extra apps, then SIGKILL survivors. Returns (killed_procs, freed_mb)."""
    all_pids = [pid for app in apps_list for pid in app["pids"]]
    est_mb = sum(app["ram_mb"] for app in apps_list)
    if not all_pids:
        return 0, 0.0

    live = []
    for pid in all_pids:
        try:
            os.kill(pid, signal.SIGTERM)
            live.append(pid)
        except ProcessLookupError:
            pass
        except PermissionError:
            pass

    deadline = time.time() + 0.6
    while live and time.time() < deadline:
        still_alive = []
        for pid in live:
            try:
                os.kill(pid, 0)
                still_alive.append(pid)
            except ProcessLookupError:
                pass
            except PermissionError:
                pass
        live = still_alive
        if live:
            time.sleep(0.08)

    for pid in live:
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass

    return len(all_pids), est_mb


# ==========================================
# MINING CORE FUNCTIONS
# ==========================================
def double_sha256(data: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def bits_to_target(nbits_hex: str) -> int:
    bits = int(nbits_hex, 16)
    exponent = bits >> 24
    mantissa = bits & 0xFFFFFF
    return mantissa * (1 << (8 * (exponent - 3)))


def build_header_prefix(job: dict, extranonce1: str, extranonce2: str) -> bytes:
    coinbase = job["coinb1"] + extranonce1 + extranonce2 + job["coinb2"]
    coinbase_hash_bin = double_sha256(binascii.unhexlify(coinbase))
    merkle_root = coinbase_hash_bin
    for branch in job["merkle_branch"]:
        merkle_root = double_sha256(merkle_root + binascii.unhexlify(branch))

    version_bin = binascii.unhexlify(job["version"])[::-1]
    prevhash_raw = binascii.unhexlify(job["prevhash"])
    prevhash_bin = b"".join(prevhash_raw[i : i + 4][::-1] for i in range(0, 32, 4))
    ntime_bin = binascii.unhexlify(job["ntime"])[::-1]
    nbits_bin = binascii.unhexlify(job["nbits"])[::-1]
    return version_bin + prevhash_bin + merkle_root + ntime_bin + nbits_bin


class WorkerStat(ctypes.Structure):
    _fields_ = [
        ("active", ctypes.c_uint8),
        ("speed", ctypes.c_double),
        ("nonce", ctypes.c_uint32),
        ("name", ctypes.c_char * 32),
        ("job", ctypes.c_char * 24),
    ]


def _silence_worker_stdio():
    """Prevent child library warnings or stdin access from interfering with curses."""
    warnings.filterwarnings("ignore")
    try:
        devnull = os.open(os.devnull, os.O_RDWR)
        os.dup2(devnull, 0)
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
        if devnull > 2:
            os.close(devnull)
    except Exception:
        pass


def _update_slot(stats_array, slot_idx: int, name: str, speed: float, job_id: str, nonce_str: str):
    slot = stats_array[slot_idx]
    slot.name = name.encode("utf-8", errors="replace")[:31]
    slot.job = job_id.encode("utf-8", errors="replace")[:23]
    slot.speed = speed
    try:
        slot.nonce = int(nonce_str, 16) if isinstance(nonce_str, str) else int(nonce_str)
    except ValueError:
        slot.nonce = 0
    slot.active = 1


def _read_shared_job(job_buf, job_len, job_version, job_lock):
    with job_lock:
        ver = job_version.value
        n = job_len.value
        if ver == 0 or n == 0:
            return 0, None
        raw = bytes(job_buf[:n])
    return ver, json.loads(raw.decode("utf-8"))


def cpu_worker(worker_id, slot_idx, job_buf, job_len, job_version, job_lock, cpu_limit_pct, stats_array, solution_queue, stop_event):
    _silence_worker_stdio()
    name = f"CPU-{worker_id:02d}"
    extranonce2_counter = 0
    pack_u32 = struct.Struct("<I").pack
    from_bytes = int.from_bytes
    sha256 = hashlib.sha256

    while not stop_event.is_set():
        current_version, job = _read_shared_job(job_buf, job_len, job_version, job_lock)
        if not job:
            time.sleep(0.08)
            continue

        extranonce1 = job["extranonce1"]
        extranonce2_size = job["extranonce2_size"]
        target = job["target"]
        target_hi = target >> 224

        en2_val = ((worker_id + 1) << 16) | (extranonce2_counter & 0xFFFF)
        extranonce2 = f"{en2_val:0{extranonce2_size * 2}x}"[-extranonce2_size * 2 :]
        extranonce2_counter += 1

        header_prefix = build_header_prefix(job, extranonce1, extranonce2)
        base_hash = sha256(header_prefix)
        _update_slot(stats_array, slot_idx, name, 0.0, job["job_id"], 0)

        t_start = time.monotonic()
        batch_t0 = t_start
        local_hashes = 0

        for nonce in range(0, 0x100000000):
            if (nonce & 0x7FFF) == 0 and nonce > 0:
                now_t = time.monotonic()
                limit = max(10, min(100, cpu_limit_pct.value))
                if limit < 100:
                    work_dt = now_t - batch_t0
                    sleep_dt = min(1.0, work_dt * (100 - limit) / limit)
                    if sleep_dt > 0.001:
                        stop_event.wait(sleep_dt)
                        now_t = time.monotonic()
                batch_t0 = now_t

                elapsed = now_t - t_start
                if elapsed > 0:
                    _update_slot(stats_array, slot_idx, name, local_hashes / elapsed, job["job_id"], nonce)
                if stop_event.is_set() or job_version.value != current_version:
                    break

            h = base_hash.copy()
            h.update(pack_u32(nonce))
            hash_result = sha256(h.digest()).digest()
            local_hashes += 1

            if from_bytes(hash_result[28:32], "little") <= target_hi:
                if from_bytes(hash_result, "little") < target:
                    solution_queue.put({
                        "job_id": job["job_id"],
                        "extranonce2": extranonce2,
                        "ntime": job["ntime"],
                        "nonce": f"{nonce:08x}",
                        "worker": name,
                    })
                    break


def gpu_worker(slot_idx, job_buf, job_len, job_version, job_lock, gpu_power, gpu_limit_pct, stats_array, solution_queue, stop_event):
    _silence_worker_stdio()
    # Enable Mesa rusticl radeonsi by default on AMD Linux if user didn't configure it
    if RUSTICL_ENABLE:
        os.environ.setdefault("RUSTICL_ENABLE", RUSTICL_ENABLE)

    try:
        import numpy as np
        import pyopencl as cl
    except ImportError:
        _update_slot(stats_array, slot_idx, "GPU-ERR", 0.0, "Missing pyopencl", 0)
        return

    gpu_device = None
    try:
        for platform in cl.get_platforms():
            devices = platform.get_devices(device_type=cl.device_type.GPU)
            if devices:
                gpu_device = devices[0]
                break
    except Exception:
        gpu_device = None

    if not gpu_device:
        _update_slot(stats_array, slot_idx, "GPU-ERR", 0.0, "No OpenCL GPU", 0)
        return

    name = f"GPU ({gpu_device.name.strip()[:22]})"
    ctx = cl.Context([gpu_device])
    queue = cl.CommandQueue(ctx)
    prg = cl.Program(ctx, OPENCL_KERNEL).build()
    kernel = prg.btc_mine
    mf = cl.mem_flags

    # Allocate OpenCL buffers once and reuse across all jobs (prevents VRAM leak)
    midstate_np = np.zeros(8, dtype=np.uint32)
    tail_np = np.zeros(3, dtype=np.uint32)
    target_np = np.zeros(8, dtype=np.uint32)
    found_np = np.zeros(2, dtype=np.uint32)

    midstate_buf = cl.Buffer(ctx, mf.READ_ONLY, size=midstate_np.nbytes)
    tail_buf = cl.Buffer(ctx, mf.READ_ONLY, size=tail_np.nbytes)
    target_buf = cl.Buffer(ctx, mf.READ_ONLY, size=target_np.nbytes)
    found_buf = cl.Buffer(ctx, mf.READ_WRITE, size=found_np.nbytes)

    _update_slot(stats_array, slot_idx, name, 0.0, "Waiting job", 0)
    extranonce2_counter = 0

    try:
        while not stop_event.is_set():
            current_version, job = _read_shared_job(job_buf, job_len, job_version, job_lock)
            if not job:
                time.sleep(0.08)
                continue

            extranonce1 = job["extranonce1"]
            extranonce2_size = job["extranonce2_size"]

            en2_val = (0xFF << 16) | (extranonce2_counter & 0xFFFF)
            extranonce2 = f"{en2_val:0{extranonce2_size * 2}x}"[-extranonce2_size * 2 :]
            extranonce2_counter += 1

            header_prefix = build_header_prefix(job, extranonce1, extranonce2)
            midstate_np[:] = compute_sha256_midstate(header_prefix[:64])
            tail_np[:] = struct.unpack(">3I", header_prefix[64:76])
            target_bytes = job["target"].to_bytes(32, "little")
            target_np[:] = struct.unpack("<8I", target_bytes)
            found_np[:] = (0, 0)

            cl.enqueue_copy(queue, midstate_buf, midstate_np)
            cl.enqueue_copy(queue, tail_buf, tail_np)
            cl.enqueue_copy(queue, target_buf, target_np)
            cl.enqueue_copy(queue, found_buf, found_np)

            nonce = 0
            while nonce < 0x100000000 and not stop_event.is_set():
                if job_version.value != current_version:
                    break

                current_power = gpu_power.value
                batch_size = min(1 << current_power, 0x100000000 - nonce)

                t0 = time.monotonic()
                kernel(queue, (batch_size,), None, midstate_buf, tail_buf, target_buf, np.uint32(nonce), found_buf)
                cl.enqueue_copy(queue, found_np, found_buf)
                queue.finish()
                dt = time.monotonic() - t0

                if found_np[0] != 0:
                    if dt > 0:
                        _update_slot(stats_array, slot_idx, name, batch_size / dt, job["job_id"], nonce)
                    solution_queue.put({
                        "job_id": job["job_id"],
                        "extranonce2": extranonce2,
                        "ntime": job["ntime"],
                        "nonce": f"{int(found_np[1]):08x}",
                        "worker": name,
                    })
                    break

                limit = max(10, min(100, gpu_limit_pct.value))
                total_dt = dt
                if limit < 100 and dt > 0:
                    sleep_dt = min(1.0, dt * (100 - limit) / limit)
                    if sleep_dt > 0.001:
                        stop_event.wait(sleep_dt)
                        total_dt = time.monotonic() - t0

                if total_dt > 0:
                    _update_slot(stats_array, slot_idx, name, batch_size / total_dt, job["job_id"], nonce)

                nonce += batch_size
    finally:
        for buf in (midstate_buf, tail_buf, target_buf, found_buf):
            try:
                buf.release()
            except Exception:
                pass


# ==========================================
# MINER CONTROLLER (NO MANAGER PROCESS)
# ==========================================
MP_CTX = multiprocessing.get_context("spawn")


class MinerEngine:
    def __init__(self):
        self.max_cpus = multiprocessing.cpu_count()
        self.max_slots = self.max_cpus + 1
        self.job_buf = MP_CTX.RawArray("B", SHARED_JOB_BYTES)
        self.job_len = MP_CTX.Value("I", 0)
        self.job_version = MP_CTX.Value("i", 0)
        self.job_lock = MP_CTX.Lock()
        self.gpu_power = MP_CTX.Value("i", CONFIG["gpu_power"])
        self.cpu_limit_pct = MP_CTX.Value("i", CONFIG["cpu_limit_pct"])
        self.gpu_limit_pct = MP_CTX.Value("i", CONFIG["gpu_limit_pct"])
        self.stats_array = MP_CTX.RawArray(WorkerStat, self.max_slots)
        self.solution_queue = MP_CTX.Queue()

        self.stop_event = None
        self.worker_stop_event = None
        self.processes = []
        self.pool_thread = None
        self.monitor_thread = None
        self.sock = None
        self.sock_lock = threading.Lock()
        self.solution_lock = threading.Lock()
        self.engine_lock = threading.RLock()
        self.is_running = False
        self.thermal_sleeping = False
        self.status_msg = "Idle"
        self.blocks_found = 0
        self.has_won = False
        self.win_info = None
        self.start_time = None
        self.won_elapsed = 0.0
        self.next_report_at = 0.0
        self.tg_status = "TG Bot Active" if (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) else "TG Disabled"
        self.tg_notice = ""
        self.ui_dirty = False
        self.ui_screen_hint = None
        self._error_last_sent = {}
        self._last_thermal_tg_at = 0.0
        self.cpu_sampler = CpuUsageSampler()
        self._extranonce1 = ""
        self._extranonce2_size = 4

        # Active settings (loaded from config.json)
        self.mode = CONFIG["mode"]
        self.cpu_threads = max(1, min(self.max_cpus, CONFIG["cpu_threads"]))
        self.fan_percent = CONFIG["fan_percent"]
        self.fan_mode = {0: "auto", 35: "quiet", 55: "medium", 90: "full"}.get(self.fan_percent, f"{self.fan_percent}%")
        self.temp_max = CONFIG["temp_max"]
        self.temp_cool = CONFIG["temp_cool"]
        self.thermal_tg_alert = CONFIG["thermal_tg_alert"]

    def sync_from_config(self):
        with self.engine_lock:
            self.mode = CONFIG["mode"]
            self.cpu_threads = max(1, min(self.max_cpus, CONFIG["cpu_threads"]))
            self.cpu_limit_pct.value = CONFIG["cpu_limit_pct"]
            self.gpu_power.value = CONFIG["gpu_power"]
            self.gpu_limit_pct.value = CONFIG["gpu_limit_pct"]
            self.fan_percent = CONFIG["fan_percent"]
            self.fan_mode = {0: "auto", 35: "quiet", 55: "medium", 90: "full"}.get(self.fan_percent, f"{self.fan_percent}%")
            self.temp_max = CONFIG["temp_max"]
            self.temp_cool = CONFIG["temp_cool"]
            self.thermal_tg_alert = CONFIG["thermal_tg_alert"]
            self.tg_status = "TG Bot Active" if (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) else "TG Disabled"

    def set_thermal_tg_alert(self, enabled: bool):
        with self.engine_lock:
            self.thermal_tg_alert = bool(enabled)
            new_cfg = dict(CONFIG)
            new_cfg["thermal_tg_alert"] = self.thermal_tg_alert
            try:
                save_config(new_cfg)
            except Exception as e:
                self.report_error("ConfigSave", str(e))

    def get_uptime(self) -> float:
        if self.has_won:
            return self.won_elapsed
        if self.start_time is None:
            return 0.0
        return max(0.0, time.monotonic() - self.start_time)

    def get_next_report_eta(self) -> float:
        if not self.is_running or self.has_won or self.next_report_at <= 0:
            return 0.0
        return max(0.0, self.next_report_at - time.monotonic())

    def _clear_stats(self):
        for i in range(self.max_slots):
            self.stats_array[i].active = 0
            self.stats_array[i].speed = 0.0
            self.stats_array[i].nonce = 0

    def get_worker_stats(self):
        res = {}
        for i in range(self.max_slots):
            slot = self.stats_array[i]
            if slot.active:
                w_name = slot.name.decode("utf-8", errors="replace")
                res[w_name] = {
                    "speed": slot.speed,
                    "job": slot.job.decode("utf-8", errors="replace"),
                    "nonce": f"0x{slot.nonce:08x}",
                }
        return res

    def _publish_job(self, params):
        job_dict = {
            "extranonce1": self._extranonce1,
            "extranonce2_size": self._extranonce2_size,
            "job_id": params[0],
            "prevhash": params[1],
            "coinb1": params[2],
            "coinb2": params[3],
            "merkle_branch": params[4],
            "version": params[5],
            "nbits": params[6],
            "ntime": params[7],
            "target": bits_to_target(params[6]),
        }
        payload = json.dumps(job_dict, separators=(",", ":")).encode("utf-8")
        if len(payload) > SHARED_JOB_BYTES:
            return
        with self.job_lock:
            self.job_buf[: len(payload)] = payload
            self.job_len.value = len(payload)
            self.job_version.value += 1

    def start(self):
        with self.engine_lock:
            if self.is_running:
                return
            self.stop_event = MP_CTX.Event()
            self.worker_stop_event = MP_CTX.Event()
            self._clear_stats()
            self.job_version.value = 0
            self.job_len.value = 0
            self.has_won = False
            self.thermal_sleeping = False
            self.win_info = None
            self.won_elapsed = 0.0
            self.tg_notice = ""
            self.start_time = time.monotonic()
            self.next_report_at = self.start_time + REPORT_INTERVAL_SEC
            self.cpu_sampler = CpuUsageSampler()
            self.status_msg = "Connecting to pool..."
            self.is_running = True
            if self.fan_percent != 0:
                set_gpu_fan_percent(self.fan_percent)

            self._launch_workers()
            self.pool_thread = threading.Thread(target=self._pool_loop, daemon=True)
            self.pool_thread.start()
            self.monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
            self.monitor_thread.start()

    def _connect_and_handshake(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(10)
        sock.connect((POOL_HOST, POOL_PORT))
        sock.settimeout(60)

        with self.sock_lock:
            self.sock = sock

        recv_buf = b""

        def read_line():
            nonlocal recv_buf
            while b"\n" not in recv_buf:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("Pool closed connection")
                recv_buf += chunk
            line, recv_buf = recv_buf.split(b"\n", 1)
            return line.decode("utf-8", errors="replace")

        sock.sendall(b'{"id": 1, "method": "mining.subscribe", "params": []}\n')

        # Read until subscribe response arrives, forwarding any early notify
        sub_ok = False
        while not sub_ok:
            msg = json.loads(read_line())
            if msg.get("id") == 1 and msg.get("result"):
                self._extranonce1 = msg["result"][1]
                self._extranonce2_size = msg["result"][2]
                sub_ok = True
            elif msg.get("method") == "mining.notify":
                self._publish_job(msg["params"])

        auth_msg = json.dumps({
            "id": 2,
            "method": "mining.authorize",
            "params": [WALLET_ADDRESS, POOL_PASSWORD],
        }) + "\n"
        sock.sendall(auth_msg.encode("utf-8"))
        self.status_msg = "Connected & Mining"
        sock.settimeout(120)

        while self.stop_event and not self.stop_event.is_set():
            try:
                raw_line = read_line()
            except socket.timeout:
                continue
            if not raw_line.strip():
                continue
            data = json.loads(raw_line)
            method = data.get("method")
            if method == "mining.notify":
                self._publish_job(data["params"])
            elif data.get("id") == 4:
                if data.get("result") is True:
                    self.status_msg = "Block accepted by pool!"
                elif data.get("error"):
                    err_txt = str(data["error"])[:60]
                    self.status_msg = f"Submit err: {err_txt[:25]}"
                    self.report_error("PoolSubmit", err_txt)

    def _pool_loop(self):
        backoff = 2
        while self.stop_event and not self.stop_event.is_set():
            try:
                self._connect_and_handshake()
                backoff = 2
            except Exception as e:
                if self.stop_event and self.stop_event.is_set():
                    break
                err_str = str(e)
                if not self.thermal_sleeping:
                    self.status_msg = f"Reconnecting ({err_str[:22]})..."
                self.report_error("Pool", err_str)
                with self.sock_lock:
                    if self.sock:
                        try:
                            self.sock.close()
                        except Exception:
                            pass
                        self.sock = None
                for _ in range(backoff * 10):
                    if not self.stop_event or self.stop_event.is_set():
                        break
                    time.sleep(0.1)
                backoff = min(30, backoff * 2)

    def _launch_workers(self):
        self.processes = []
        slot = 0
        if self.mode in ("gpu", "both"):
            p = MP_CTX.Process(
                target=gpu_worker,
                args=(
                    slot,
                    self.job_buf,
                    self.job_len,
                    self.job_version,
                    self.job_lock,
                    self.gpu_power,
                    self.gpu_limit_pct,
                    self.stats_array,
                    self.solution_queue,
                    self.worker_stop_event,
                ),
            )
            p.start()
            self.processes.append(p)
            slot += 1

        if self.mode in ("cpu", "both"):
            for i in range(self.cpu_threads):
                p = MP_CTX.Process(
                    target=cpu_worker,
                    args=(
                        i,
                        slot,
                        self.job_buf,
                        self.job_len,
                        self.job_version,
                        self.job_lock,
                        self.cpu_limit_pct,
                        self.stats_array,
                        self.solution_queue,
                        self.worker_stop_event,
                    ),
                )
                p.start()
                self.processes.append(p)
                slot += 1

    def _stop_workers(self):
        if self.worker_stop_event:
            self.worker_stop_event.set()
        if not self.processes:
            self._clear_stats()
            return
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline and any(p.is_alive() for p in self.processes):
            time.sleep(0.05)
        for p in self.processes:
            if p.is_alive():
                p.terminate()
        deadline = time.monotonic() + 0.35
        while time.monotonic() < deadline and any(p.is_alive() for p in self.processes):
            time.sleep(0.05)
        for p in self.processes:
            if p.is_alive():
                p.kill()
        for p in self.processes:
            p.join(timeout=0.2)
        self.processes = []
        self._clear_stats()

    def _close_sock(self):
        with self.sock_lock:
            if self.sock:
                try:
                    self.sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass
                try:
                    self.sock.close()
                except Exception:
                    pass
                self.sock = None

    def send_status_report(self, tag: str = "Hourly"):
        stats = self.get_worker_stats()
        total_spd = sum(v["speed"] for v in stats.values())
        uptime_str = format_duration(self.get_uptime())
        cpu_pct = self.cpu_sampler.sample()
        cpu_pct_str = f"{cpu_pct:.1f}%" if cpu_pct is not None else "N/A"
        cpu_temp = get_cpu_temp()
        load1, load5, load15 = os.getloadavg()
        ram_used, ram_total, ram_pct = get_ram_usage()
        gpu_edge, gpu_junc, gpu_fan, gpu_pwr = get_gpu_detailed()

        log_line = (
            f"[{tag}] Uptime={uptime_str} | Hashrate={format_speed(total_spd)} | "
            f"CPU={cpu_pct_str} ({cpu_temp}, load {load1:.2f}/{load5:.2f}) | "
            f"RAM={ram_used:.1f}/{ram_total:.1f}GB ({ram_pct:.0f}%) | "
            f"GPU=Edge {gpu_edge}, Junc {gpu_junc}, Fan {gpu_fan}, Pwr {gpu_pwr} | "
            f"Status={self.status_msg}"
        )
        append_miner_log(log_line)

        tg_text = (
            f"📊 System & Miner Report ({tag})\n"
            f"⏱ Uptime: {uptime_str}\n"
            f"⚡ Total Hashrate: {format_speed(total_spd)} ({self.mode.upper()})\n"
            f"🖥 CPU: {cpu_pct_str} | Temp: {cpu_temp} | Load: {load1:.2f}, {load5:.2f}\n"
            f"🎮 GPU: Temp {gpu_edge} (Hotspot: {gpu_junc}) | Fan: {gpu_fan} | Power: {gpu_pwr}\n"
            f"💾 RAM: {ram_used:.1f}/{ram_total:.1f} GB ({ram_pct:.0f}%)\n"
            f"📡 Status: {self.status_msg}"
        )
        ok, msg = send_telegram_message(tg_text)
        self.tg_status = msg
        self.tg_notice = msg
        return ok, msg

    def report_error(self, source: str, err_msg: str):
        clean_err = str(err_msg).strip()[:180]
        append_miner_log(f"[ERROR] [{source}] {clean_err}")
        key = f"{source}:{clean_err[:40]}"
        now = time.monotonic()
        if now - self._error_last_sent.get(key, 0.0) < float(ERROR_REPORT_COOLDOWN_SEC):
            return
        self._error_last_sent[key] = now
        uptime_str = format_duration(self.get_uptime())

        def _send():
            ok, res = send_telegram_message(
                f"⚠️ MINER ERROR ({source})\n"
                f"❌ {clean_err}\n"
                f"⏱ Uptime: {uptime_str}"
            )
            if ok:
                self.tg_status = res

        threading.Thread(target=_send, daemon=True).start()

    def _get_monitored_temp(self):
        gpu_t = get_gpu_temp_c()
        cpu_t = get_cpu_temp_c()
        if self.mode == "gpu":
            return ("GPU", gpu_t) if gpu_t is not None else ("CPU", cpu_t)
        if self.mode == "cpu":
            return ("CPU", cpu_t) if cpu_t is not None else ("GPU", gpu_t)
        candidates = []
        if gpu_t is not None:
            candidates.append(("GPU", gpu_t))
        if cpu_t is not None:
            candidates.append(("CPU", cpu_t))
        if not candidates:
            return ("Sensor", None)
        return max(candidates, key=lambda x: x[1])

    def _check_thermal_sleep(self):
        if not self.is_running or self.has_won:
            return
        dev, cur_t = self._get_monitored_temp()
        if cur_t is None:
            return

        if not self.thermal_sleeping and cur_t >= self.temp_max:
            with self.engine_lock:
                if not self.is_running or self.has_won or self.thermal_sleeping:
                    return
                self.thermal_sleeping = True
                self._stop_workers()
                self.status_msg = f"THERMAL SLEEP ({dev} {cur_t}C -> {self.temp_cool}C)"
                self.ui_dirty = True
            append_miner_log(f"[THERMAL-SLEEP] {dev}={cur_t}C >= {self.temp_max}C, paused until <= {self.temp_cool}C")
            if self.thermal_tg_alert:
                now = time.monotonic()
                if now - self._last_thermal_tg_at >= float(THERMAL_TG_COOLDOWN_SEC):
                    self._last_thermal_tg_at = now
                    threading.Thread(
                        target=send_telegram_message,
                        args=(
                            f"🔥 THERMAL SLEEP ACTIVATED!\n"
                            f"🌡 {dev} Temp reached {cur_t}C (Limit: {self.temp_max}C)\n"
                            f"⏸ Mining paused until cooled down to {self.temp_cool}C.",
                        ),
                        daemon=True,
                    ).start()
        elif self.thermal_sleeping:
            if cur_t <= self.temp_cool:
                with self.engine_lock:
                    if not self.is_running or self.has_won or not self.thermal_sleeping:
                        return
                    self.thermal_sleeping = False
                    self.worker_stop_event = MP_CTX.Event()
                    self._launch_workers()
                    self.status_msg = "Connected & Mining"
                    self.ui_dirty = True
                append_miner_log(f"[THERMAL-WAKE] {dev}={cur_t}C <= {self.temp_cool}C, mining resumed")
            else:
                self.status_msg = f"THERMAL SLEEP ({dev} {cur_t}C -> {self.temp_cool}C)"

    def _check_worker_errors(self):
        if self.thermal_sleeping or not self.is_running or self.has_won:
            return
        stats = self.get_worker_stats()
        if "GPU-ERR" in stats:
            self.report_error("GPU", stats["GPU-ERR"]["job"])
        for p in self.processes:
            if not p.is_alive() and p.exitcode not in (0, None, -15, -9):
                self.report_error("Worker", f"Process {p.name} exited with code {p.exitcode}")

    def _monitor_loop(self):
        while self.stop_event and not self.stop_event.is_set():
            try:
                self.check_solutions()
                if self.has_won:
                    break
                self._check_thermal_sleep()
                self._check_worker_errors()
                if time.monotonic() >= self.next_report_at:
                    self.next_report_at = time.monotonic() + REPORT_INTERVAL_SEC
                    self.send_status_report("Hourly")
            except Exception as e:
                self.report_error("Monitor", str(e))
            if self.stop_event.wait(1.0):
                break

    def check_solutions(self):
        with self.solution_lock:
            if self.has_won:
                return
            try:
                sol = self.solution_queue.get_nowait()
            except Exception:
                return

            self.won_elapsed = self.get_uptime()
            self.has_won = True
            self.blocks_found += 1
            self.win_info = {
                "nonce": sol["nonce"],
                "job_id": sol["job_id"],
                "worker": sol["worker"],
                "elapsed": format_duration(self.won_elapsed),
            }
            self.status_msg = f"YOU WON! BLOCK FOUND! Nonce: {sol['nonce']}"

            submit_msg = json.dumps({
                "id": 4,
                "method": "mining.submit",
                "params": [WALLET_ADDRESS, sol["job_id"], sol["extranonce2"], sol["ntime"], sol["nonce"]],
            }) + "\n"
            with self.sock_lock:
                if self.sock:
                    try:
                        self.sock.sendall(submit_msg.encode("utf-8"))
                    except Exception:
                        pass

            # Stop all mining workers immediately on win!
            self.is_running = False
            self.thermal_sleeping = False
            if self.stop_event:
                self.stop_event.set()
            self._stop_workers()

            gpu_edge, _, gpu_fan, _ = get_gpu_detailed()
            cpu_temp = get_cpu_temp()
            append_miner_log(
                f"[WIN] YOU WON! BLOCK FOUND! Nonce={sol['nonce']} Job={sol['job_id']} "
                f"Worker={sol['worker']} Uptime={self.win_info['elapsed']} "
                f"GPU_Temp={gpu_edge} CPU_Temp={cpu_temp} Fan={gpu_fan}"
            )

            def _notify_win_and_close():
                win_msg = (
                    "🎉 YOU WON! BLOCK FOUND!\n"
                    f"✅ Mining stopped automatically.\n"
                    f"🔑 Nonce: {sol['nonce']}\n"
                    f"📦 Job: {sol['job_id']}\n"
                    f"⚙ Worker: {sol['worker']}\n"
                    f"⏱ Mining Uptime: {self.win_info['elapsed']}\n"
                    f"💰 Wallet: {WALLET_ADDRESS}"
                )
                _, tg_res = send_telegram_message(win_msg)
                self.tg_status = tg_res
                time.sleep(2.0)
                self._close_sock()

            threading.Thread(target=_notify_win_and_close, daemon=True).start()

    def stop(self):
        with self.engine_lock:
            if self.stop_event:
                self.stop_event.set()
            self._close_sock()
            self._stop_workers()
            if self.monitor_thread and self.monitor_thread.is_alive() and threading.current_thread() is not self.monitor_thread:
                self.monitor_thread.join(timeout=1.5)
            self.monitor_thread = None
            self.is_running = False
            self.thermal_sleeping = False
            self.has_won = False
            self.win_info = None
            self.start_time = None
            self.status_msg = "Idle"

    def apply_settings(self, mode, gpu_pow, cpu_thr, fan_val, cpu_lim=None, gpu_lim=None, temp_max=None, temp_cool=None, thermal_tg_alert=None):
        with self.engine_lock:
            cpu_thr = max(1, min(self.max_cpus, int(cpu_thr)))
            restart_needed = (mode != self.mode) or (cpu_thr != self.cpu_threads)
            pct = parse_fan_value(fan_val)
            self.mode = mode
            self.gpu_power.value = max(16, min(26, int(gpu_pow)))
            self.cpu_threads = cpu_thr
            if cpu_lim is not None:
                self.cpu_limit_pct.value = max(10, min(100, int(cpu_lim)))
            if gpu_lim is not None:
                self.gpu_limit_pct.value = max(10, min(100, int(gpu_lim)))
            if temp_max is not None:
                self.temp_max = max(55, min(95, int(temp_max)))
            if temp_cool is not None:
                self.temp_cool = max(35, min(self.temp_max - 5, int(temp_cool)))
            elif self.temp_cool >= self.temp_max:
                self.temp_cool = max(35, self.temp_max - 5)
            if thermal_tg_alert is not None:
                self.thermal_tg_alert = bool(thermal_tg_alert)

            self.fan_percent = pct
            self.fan_mode = {0: "auto", 35: "quiet", 55: "medium", 90: "full"}.get(pct, f"{pct}%")
            fan_msg = set_gpu_fan_percent(pct)
            if fan_msg.startswith("Fan err:"):
                self.report_error("FanControl", fan_msg)

            new_cfg = dict(CONFIG)
            new_cfg.update({
                "mode": self.mode,
                "cpu_threads": self.cpu_threads,
                "cpu_limit_pct": self.cpu_limit_pct.value,
                "gpu_power": self.gpu_power.value,
                "gpu_limit_pct": self.gpu_limit_pct.value,
                "fan_percent": self.fan_percent,
                "temp_max": self.temp_max,
                "temp_cool": self.temp_cool,
                "thermal_tg_alert": self.thermal_tg_alert,
            })
            try:
                save_config(new_cfg)
            except Exception as e:
                self.report_error("ConfigSave", str(e))

            if self.is_running and restart_needed:
                self.stop()
                self.start()
            return fan_msg


# ==========================================
# TELEGRAM BOT REMOTE CONTROL
# ==========================================
class TelegramBotController:
    def __init__(self, engine: MinerEngine):
        self.engine = engine
        self.stop_event = threading.Event()
        self.thread = None
        self.action_thread = None
        self._action_queue = queue.Queue()
        self.offset = 0
        self.pending = self._snapshot_settings()
        self.cached_apps = []
        self.cpu_sampler = CpuUsageSampler()

    def _snapshot_settings(self):
        return {
            "mode": self.engine.mode,
            "pow": self.engine.gpu_power.value,
            "cpu": self.engine.cpu_threads,
            "cpu_lim": self.engine.cpu_limit_pct.value,
            "gpu_lim": self.engine.gpu_limit_pct.value,
            "fan": self.engine.fan_percent,
            "temp_max": self.engine.temp_max,
            "temp_cool": self.engine.temp_cool,
            "temp_alert": self.engine.thermal_tg_alert,
        }

    def start(self):
        if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
            return
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.action_thread = threading.Thread(target=self._action_loop, daemon=True)
        self.action_thread.start()
        self.thread = threading.Thread(target=self._poll_loop, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        self._action_queue.put(None)

    def _main_panel(self):
        stats = self.engine.get_worker_stats()
        total_spd = sum(v["speed"] for v in stats.values())
        gpu_edge, gpu_junc, gpu_fan, gpu_pwr = get_gpu_detailed()
        cpu_temp = get_cpu_temp()
        cpu_pct = self.cpu_sampler.sample()
        cpu_pct_str = f"{cpu_pct:.1f}%" if cpu_pct is not None else "N/A"
        fan_label = get_fan_label(self.engine.fan_percent)

        if self.engine.has_won and self.engine.win_info:
            wi = self.engine.win_info
            state_line = f"🎉 YOU WON! BLOCK FOUND! (Nonce: {wi['nonce']} | Time: {wi['elapsed']})"
        elif self.engine.thermal_sleeping:
            state_line = f"🔥 {self.engine.status_msg}"
        elif self.engine.is_running:
            state_line = f"🟢 Mining Active ({self.engine.status_msg})"
        else:
            state_line = "⚪ Idle (Stopped)"

        cpu_mode_tag = "Single-Core" if self.engine.cpu_threads == 1 else f"Multi-Core {self.engine.cpu_threads}/{self.engine.max_cpus}"
        alert_label = "ON" if self.engine.thermal_tg_alert else "OFF"
        text = (
            "⛏ Miner Control Panel\n"
            f"{state_line}\n"
            f"⏱ Uptime: {format_duration(self.engine.get_uptime())}\n"
            f"⚡ Hashrate: {format_speed(total_spd)}\n"
            f"🖥 CPU: {cpu_pct_str} | Temp: {cpu_temp} | {cpu_mode_tag} @ {self.engine.cpu_limit_pct.value}%\n"
            f"🎮 GPU: {gpu_edge} (Hotspot: {gpu_junc}) | Fan: {gpu_fan} | {gpu_pwr} | Limit: {self.engine.gpu_limit_pct.value}%\n"
            f"🌡 Thermal Sleep: >= {self.engine.temp_max}C | Cool: <= {self.engine.temp_cool}C | TG Alert: {alert_label}\n"
            f"⚙ Settings: {self.engine.mode.upper()} | Batch: 2^{self.engine.gpu_power.value} | Fan: {fan_label}"
        )

        toggle_btn = (
            {"text": "⏹ Stop Mining", "callback_data": "m:stop"}
            if self.engine.is_running
            else {"text": "▶ Start Mining", "callback_data": "m:start"}
        )
        alert_btn = (
            {"text": "🔔 Temp Alert: ON", "callback_data": "m:tempalert"}
            if self.engine.thermal_tg_alert
            else {"text": "🔕 Temp Alert: OFF", "callback_data": "m:tempalert"}
        )
        markup = {
            "inline_keyboard": [
                [toggle_btn, {"text": "🔄 Refresh", "callback_data": "m:menu"}],
                [{"text": "⚙ Settings", "callback_data": "s:open"}, {"text": "📊 Log & Send Report", "callback_data": "m:report"}],
                [{"text": "🧹 Close Extra Apps", "callback_data": "c:scan"}, alert_btn],
            ]
        }
        return text, markup

    def _settings_panel(self, note: str = ""):
        p = self.pending
        fan_label = get_fan_label(p["fan"])
        cpu_tag = "1 (Single-Core)" if p["cpu"] == 1 else f"{p['cpu']} / {self.engine.max_cpus} (Multi-Core)"
        alert_tag = "ON" if p["temp_alert"] else "OFF"
        header = f"{note}\n\n" if note else ""
        text = (
            f"{header}⚙ Miner Settings (Pending Apply)\n"
            f"• Mining Mode: {p['mode'].upper()}\n"
            f"• CPU Cores: {cpu_tag}\n"
            f"• CPU Usage Limit: {p['cpu_lim']}%\n"
            f"• GPU Batch Power: 2^{p['pow']} ({1 << p['pow']:,})\n"
            f"• GPU Usage Limit: {p['gpu_lim']}%\n"
            f"• GPU Fan: {fan_label}\n"
            f"• Thermal Sleep: Max {p['temp_max']}C / Cool {p['temp_cool']}C\n"
            f"• High-Temp TG Alert: {alert_tag}\n\n"
            "Adjust values below and press Apply when ready:"
        )

        def mark(cur, target, label):
            return f"✓ {label}" if cur == target else label

        markup = {
            "inline_keyboard": [
                [
                    {"text": mark(p["mode"], "gpu", "GPU"), "callback_data": "s:mode:gpu"},
                    {"text": mark(p["mode"], "cpu", "CPU"), "callback_data": "s:mode:cpu"},
                    {"text": mark(p["mode"], "both", "BOTH"), "callback_data": "s:mode:both"},
                ],
                [
                    {"text": "- Core", "callback_data": "s:cpu:-"},
                    {"text": f"Cores: {p['cpu']}", "callback_data": "s:noop"},
                    {"text": "+ Core", "callback_data": "s:cpu:+"},
                ],
                [
                    {"text": "-10% CPU", "callback_data": "s:cpulim:-"},
                    {"text": f"CPU: {p['cpu_lim']}%", "callback_data": "s:noop"},
                    {"text": "+10% CPU", "callback_data": "s:cpulim:+"},
                ],
                [
                    {"text": "- Batch", "callback_data": "s:pow:-"},
                    {"text": f"2^{p['pow']}", "callback_data": "s:noop"},
                    {"text": "+ Batch", "callback_data": "s:pow:+"},
                ],
                [
                    {"text": "-10% GPU", "callback_data": "s:gpulim:-"},
                    {"text": f"GPU: {p['gpu_lim']}%", "callback_data": "s:noop"},
                    {"text": "+10% GPU", "callback_data": "s:gpulim:+"},
                ],
                [
                    {"text": mark(p["fan"], 0, "🌀 Auto"), "callback_data": "s:fan:auto"},
                    {"text": mark(p["fan"], 35, "🔇 Quiet"), "callback_data": "s:fan:quiet"},
                    {"text": mark(p["fan"], 55, "💨 Medium"), "callback_data": "s:fan:medium"},
                    {"text": mark(p["fan"], 90, "🔥 Full 90%"), "callback_data": "s:fan:full"},
                ],
                [
                    {"text": "-5% Fan", "callback_data": "s:fan:-"},
                    {"text": f"Fan: {fan_label}", "callback_data": "s:noop"},
                    {"text": "+5% Fan", "callback_data": "s:fan:+"},
                ],
                [
                    {"text": "-5C Max Hot", "callback_data": "s:tmax:-"},
                    {"text": f"Max Hot: {p['temp_max']}C", "callback_data": "s:noop"},
                    {"text": "+5C Max Hot", "callback_data": "s:tmax:+"},
                ],
                [
                    {"text": "-5C Cool", "callback_data": "s:tcool:-"},
                    {"text": f"Cool Wake: {p['temp_cool']}C", "callback_data": "s:noop"},
                    {"text": "+5C Cool", "callback_data": "s:tcool:+"},
                ],
                [
                    {"text": mark(p["temp_alert"], True, "🔔 Temp Alert: ON"), "callback_data": "s:tempalert:on"},
                    {"text": mark(p["temp_alert"], False, "🔕 Temp Alert: OFF"), "callback_data": "s:tempalert:off"},
                ],
                [
                    {"text": "✅ Apply Settings", "callback_data": "s:apply"},
                    {"text": "🔙 Back", "callback_data": "m:menu"},
                ],
            ]
        }
        return text, markup

    def _cleanup_panel(self):
        worker_pids = [p.pid for p in self.engine.processes if p.pid]
        self.cached_apps = scan_extra_apps(extra_protected_pids=worker_pids)
        if not self.cached_apps:
            text = "🧹 No extra running apps found."
            markup = {"inline_keyboard": [[{"text": "🔄 Scan Again", "callback_data": "c:scan"}, {"text": "🔙 Back", "callback_data": "m:menu"}]]}
            return text, markup

        total_procs = sum(len(a["pids"]) for a in self.cached_apps)
        total_ram = sum(a["ram_mb"] for a in self.cached_apps)
        lines = [f"🧹 Extra Apps Found ({len(self.cached_apps)} apps, ~{total_ram:.0f} MB RAM):"]
        for app in self.cached_apps[:12]:
            lines.append(f"• {app['app']} ({len(app['pids'])} procs, {app['ram_mb']:.0f} MB)")
        if len(self.cached_apps) > 12:
            lines.append(f"... and {len(self.cached_apps) - 12} more")
        lines.append(f"\nTotal processes: {total_procs} (OS, Desktop Shell, Terminal & Miner protected)")

        markup = {
            "inline_keyboard": [
                [{"text": "💥 Close & Kill All Extra Apps", "callback_data": "c:kill"}],
                [{"text": "🔄 Refresh List", "callback_data": "c:scan"}, {"text": "🔙 Back", "callback_data": "m:menu"}],
            ]
        }
        return "\n".join(lines), markup

    def _send_startup_buttons(self):
        tg_api_call(
            "setMyCommands",
            {
                "commands": [
                    {"command": "menu", "description": "Open Control Panel"},
                    {"command": "status", "description": "Show Miner & System Status"},
                    {"command": "settings", "description": "Open Settings Panel"},
                    {"command": "start_mine", "description": "Start Mining"},
                    {"command": "stop_mine", "description": "Stop Mining"},
                    {"command": "cleanup", "description": "Scan & Close Extra Apps"},
                    {"command": "tempalert", "description": "Toggle High-Temp Alert (on/off)"},
                ]
            },
            timeout=8,
        )
        # Clear any old bottom reply keyboard so only clean inline buttons are used
        send_telegram_message("🤖 Miner Bot Online!", reply_markup={"remove_keyboard": True})
        body, markup = self._main_panel()
        send_telegram_message(body, reply_markup=markup)

    def _edit_or_send(self, chat_id, msg_id, text, markup=None):
        params = {"chat_id": chat_id, "message_id": msg_id, "text": text}
        if markup is not None:
            params["reply_markup"] = markup
        ok, _ = tg_api_call("editMessageText", params, timeout=10)
        if not ok:
            send_telegram_message(text, reply_markup=markup)

    def _handle_message(self, msg: dict):
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if chat_id != str(TELEGRAM_CHAT_ID):
            return
        text = (msg.get("text") or "").strip()
        if not text:
            return
        parts = text.split()
        cmd = parts[0].lower().split("@")[0]
        arg = parts[1].lower() if len(parts) > 1 else ""

        if cmd in ("/start", "/menu", "/help", "/status"):
            body, markup = self._main_panel()
            send_telegram_message(body, reply_markup=markup)
        elif cmd == "/settings":
            self.pending = self._snapshot_settings()
            body, markup = self._settings_panel()
            send_telegram_message(body, reply_markup=markup)
        elif cmd == "/cleanup":
            body, markup = self._cleanup_panel()
            send_telegram_message(body, reply_markup=markup)
        elif cmd == "/start_mine":
            self.engine.start()
            self.engine.ui_screen_hint = "MINING"
            self.engine.ui_dirty = True
            body, markup = self._main_panel()
            send_telegram_message(body, reply_markup=markup)
        elif cmd == "/stop_mine":
            self.engine.stop()
            self.engine.ui_screen_hint = "MENU"
            self.engine.ui_dirty = True
            body, markup = self._main_panel()
            send_telegram_message(body, reply_markup=markup)
        elif cmd == "/fan" and arg:
            res = self.engine.apply_settings(self.engine.mode, self.engine.gpu_power.value, self.engine.cpu_threads, arg)
            self.engine.tg_notice = f"TG: {res}"
            self.engine.ui_dirty = True
            body, markup = self._main_panel()
            send_telegram_message(f"✅ {res}\n\n{body}", reply_markup=markup)
        elif cmd == "/mode" and arg in ("gpu", "cpu", "both"):
            res = self.engine.apply_settings(arg, self.engine.gpu_power.value, self.engine.cpu_threads, self.engine.fan_percent)
            self.engine.tg_notice = f"TG: Mode={arg.upper()} ({res})"
            self.engine.ui_dirty = True
            body, markup = self._main_panel()
            send_telegram_message(f"✅ Mode -> {arg.upper()}\n\n{body}", reply_markup=markup)
        elif cmd == "/cpu" and arg:
            if arg == "single":
                cores = 1
            elif arg == "multi":
                cores = max(2, self.engine.max_cpus - 1)
            else:
                try:
                    cores = max(1, min(self.engine.max_cpus, int(arg)))
                except ValueError:
                    cores = self.engine.cpu_threads
            self.engine.apply_settings(self.engine.mode, self.engine.gpu_power.value, cores, self.engine.fan_percent)
            tag = "Single-Core (1)" if cores == 1 else f"Multi-Core ({cores})"
            self.engine.tg_notice = f"TG: CPU={tag}"
            self.engine.ui_dirty = True
            body, markup = self._main_panel()
            send_telegram_message(f"✅ CPU Cores -> {tag}\n\n{body}", reply_markup=markup)
        elif cmd == "/cpulimit" and arg:
            try:
                lim = max(10, min(100, int(arg.rstrip("%"))))
                self.engine.apply_settings(self.engine.mode, self.engine.gpu_power.value, self.engine.cpu_threads, self.engine.fan_percent, cpu_lim=lim)
                self.engine.tg_notice = f"TG: CPU Limit={lim}%"
                self.engine.ui_dirty = True
                body, markup = self._main_panel()
                send_telegram_message(f"✅ CPU Limit -> {lim}%\n\n{body}", reply_markup=markup)
            except ValueError:
                pass
        elif cmd == "/gpulimit" and arg:
            try:
                lim = max(10, min(100, int(arg.rstrip("%"))))
                self.engine.apply_settings(self.engine.mode, self.engine.gpu_power.value, self.engine.cpu_threads, self.engine.fan_percent, gpu_lim=lim)
                self.engine.tg_notice = f"TG: GPU Limit={lim}%"
                self.engine.ui_dirty = True
                body, markup = self._main_panel()
                send_telegram_message(f"✅ GPU Limit -> {lim}%\n\n{body}", reply_markup=markup)
            except ValueError:
                pass
        elif cmd == "/temp" and arg:
            try:
                tmax = int(parts[1].rstrip("cC"))
                tcool = int(parts[2].rstrip("cC")) if len(parts) > 2 else self.engine.temp_cool
                self.engine.apply_settings(
                    self.engine.mode, self.engine.gpu_power.value, self.engine.cpu_threads,
                    self.engine.fan_percent, temp_max=tmax, temp_cool=tcool
                )
                self.engine.tg_notice = f"TG: Temp {self.engine.temp_max}C/{self.engine.temp_cool}C"
                self.engine.ui_dirty = True
                body, markup = self._main_panel()
                send_telegram_message(f"✅ Thermal Sleep: Max {self.engine.temp_max}C / Cool {self.engine.temp_cool}C\n\n{body}", reply_markup=markup)
            except ValueError:
                pass
        elif cmd == "/tempalert":
            if arg in ("on", "1", "true", "enable"):
                new_state = True
            elif arg in ("off", "0", "false", "disable"):
                new_state = False
            else:
                new_state = not self.engine.thermal_tg_alert
            self.engine.set_thermal_tg_alert(new_state)
            self.pending["temp_alert"] = new_state
            tag = "ON" if new_state else "OFF"
            self.engine.tg_notice = f"TG: High-Temp Alert {tag}"
            self.engine.ui_dirty = True
            body, markup = self._main_panel()
            send_telegram_message(f"✅ High-Temp Alert -> {tag}\n\n{body}", reply_markup=markup)
        else:
            body, markup = self._main_panel()
            send_telegram_message(body, reply_markup=markup)

    def _handle_callback(self, cb: dict):
        cb_id = cb.get("id")
        msg = cb.get("message") or {}
        chat_id = str(msg.get("chat", {}).get("id", ""))
        from_id = str(cb.get("from", {}).get("id", ""))
        if chat_id != str(TELEGRAM_CHAT_ID) and from_id != str(TELEGRAM_CHAT_ID):
            return
        msg_id = msg.get("message_id")
        data = cb.get("data", "")
        toast = ""

        if data == "m:menu":
            body, markup = self._main_panel()
            self._edit_or_send(chat_id, msg_id, body, markup)
        elif data == "m:start":
            self.engine.start()
            self.engine.ui_screen_hint = "MINING"
            self.engine.ui_dirty = True
            toast = "Mining started"
            body, markup = self._main_panel()
            self._edit_or_send(chat_id, msg_id, body, markup)
        elif data == "m:stop":
            self.engine.stop()
            self.engine.ui_screen_hint = "MENU"
            self.engine.ui_dirty = True
            toast = "Mining stopped"
            body, markup = self._main_panel()
            self._edit_or_send(chat_id, msg_id, body, markup)
        elif data == "m:report":
            ok, status = self.engine.send_status_report("Telegram")
            self.engine.ui_dirty = True
            toast = "Report logged & sent" if ok else status
        elif data == "m:tempalert":
            new_state = not self.engine.thermal_tg_alert
            self.engine.set_thermal_tg_alert(new_state)
            self.pending["temp_alert"] = new_state
            tag = "ON" if new_state else "OFF"
            self.engine.tg_notice = f"TG: High-Temp Alert {tag}"
            self.engine.ui_dirty = True
            toast = f"High-Temp Alert: {tag}"
            body, markup = self._main_panel()
            self._edit_or_send(chat_id, msg_id, body, markup)
        elif data == "s:open":
            self.pending = self._snapshot_settings()
            body, markup = self._settings_panel()
            self._edit_or_send(chat_id, msg_id, body, markup)
        elif data == "s:apply":
            p = self.pending
            fan_msg = self.engine.apply_settings(
                p["mode"], p["pow"], p["cpu"], p["fan"],
                cpu_lim=p["cpu_lim"], gpu_lim=p["gpu_lim"],
                temp_max=p["temp_max"], temp_cool=p["temp_cool"],
                thermal_tg_alert=p["temp_alert"],
            )
            self.engine.tg_notice = f"TG Applied: {fan_msg}"
            self.engine.ui_dirty = True
            toast = f"Applied ({fan_msg})"
            body, markup = self._settings_panel(note=f"✅ Settings applied on system! ({fan_msg})")
            self._edit_or_send(chat_id, msg_id, body, markup)
        elif data == "c:scan":
            body, markup = self._cleanup_panel()
            self._edit_or_send(chat_id, msg_id, body, markup)
        elif data == "c:kill":
            if not self.cached_apps:
                worker_pids = [p.pid for p in self.engine.processes if p.pid]
                self.cached_apps = scan_extra_apps(extra_protected_pids=worker_pids)
            if not self.cached_apps:
                toast = "No extra apps found"
                body, markup = self._cleanup_panel()
            else:
                app_cnt = len(self.cached_apps)
                killed_procs, freed_mb = kill_extra_apps(self.cached_apps)
                self.cached_apps = []
                self.engine.tg_notice = f"TG Killed {app_cnt} app(s) (~{freed_mb:.0f} MB)"
                self.engine.ui_dirty = True
                toast = f"Closed {app_cnt} app(s) (~{freed_mb:.0f} MB)"
                body = f"✅ Closed {app_cnt} app(s) ({killed_procs} procs) and freed ~{freed_mb:.0f} MB RAM."
                markup = {"inline_keyboard": [[{"text": "🔄 Scan Again", "callback_data": "c:scan"}, {"text": "🔙 Main Menu", "callback_data": "m:menu"}]]}
            self._edit_or_send(chat_id, msg_id, body, markup)

        if cb_id:
            ans = {"callback_query_id": cb_id}
            if toast:
                ans["text"] = toast
            tg_api_call("answerCallbackQuery", ans, timeout=5, channel="ack")

    @staticmethod
    def _ack_fast(cb_id: str):
        if cb_id:
            tg_api_call("answerCallbackQuery", {"callback_query_id": cb_id}, timeout=5, channel="ack")

    def _apply_pending_tweak(self, data: str) -> bool:
        if data.startswith("s:mode:"):
            val = data.split(":")[-1]
            if val in ("gpu", "cpu", "both"):
                self.pending["mode"] = val
            return True
        if data == "s:pow:-":
            self.pending["pow"] = max(16, self.pending["pow"] - 1)
            return True
        if data == "s:pow:+":
            self.pending["pow"] = min(26, self.pending["pow"] + 1)
            return True
        if data == "s:cpu:single":
            self.pending["cpu"] = 1
            return True
        if data == "s:cpu:multi":
            self.pending["cpu"] = max(2, self.engine.max_cpus - 1)
            return True
        if data == "s:cpu:-":
            self.pending["cpu"] = max(1, self.pending["cpu"] - 1)
            return True
        if data == "s:cpu:+":
            self.pending["cpu"] = min(self.engine.max_cpus, self.pending["cpu"] + 1)
            return True
        if data == "s:cpulim:-":
            self.pending["cpu_lim"] = max(10, self.pending["cpu_lim"] - 10)
            return True
        if data == "s:cpulim:+":
            self.pending["cpu_lim"] = min(100, self.pending["cpu_lim"] + 10)
            return True
        if data == "s:gpulim:-":
            self.pending["gpu_lim"] = max(10, self.pending["gpu_lim"] - 10)
            return True
        if data == "s:gpulim:+":
            self.pending["gpu_lim"] = min(100, self.pending["gpu_lim"] + 10)
            return True
        if data == "s:fan:-":
            self.pending["fan"] = step_fan_percent(self.pending["fan"], -5)
            return True
        if data == "s:fan:+":
            self.pending["fan"] = step_fan_percent(self.pending["fan"], 5)
            return True
        if data.startswith("s:fan:"):
            self.pending["fan"] = parse_fan_value(data.split(":")[-1])
            return True
        if data == "s:tmax:-":
            self.pending["temp_max"] = max(55, self.pending["temp_max"] - 5)
            if self.pending["temp_cool"] >= self.pending["temp_max"]:
                self.pending["temp_cool"] = max(35, self.pending["temp_max"] - 5)
            return True
        if data == "s:tmax:+":
            self.pending["temp_max"] = min(95, self.pending["temp_max"] + 5)
            return True
        if data == "s:tcool:-":
            self.pending["temp_cool"] = max(35, self.pending["temp_cool"] - 5)
            return True
        if data == "s:tcool:+":
            self.pending["temp_cool"] = min(self.pending["temp_max"] - 5, self.pending["temp_cool"] + 5)
            return True
        if data == "s:tempalert:on":
            self.pending["temp_alert"] = True
            return True
        if data == "s:tempalert:off":
            self.pending["temp_alert"] = False
            return True
        return False

    def _action_loop(self):
        while not self.stop_event.is_set():
            try:
                item = self._action_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            kind, payload = item
            try:
                if kind == "msg":
                    self._handle_message(payload)
                elif kind == "cb":
                    msg = payload.get("message") or {}
                    chat_id = str(msg.get("chat", {}).get("id", ""))
                    from_id = str((payload.get("from") or {}).get("id", ""))
                    if chat_id != str(TELEGRAM_CHAT_ID) and from_id != str(TELEGRAM_CHAT_ID):
                        continue
                    # Coalesce consecutive rapid setting taps into one message edit
                    data = payload.get("data", "")
                    if self._apply_pending_tweak(data):
                        msg_id = msg.get("message_id")
                        while not self._action_queue.empty():
                            nxt = self._action_queue.queue[0]
                            if nxt and nxt[0] == "cb" and self._apply_pending_tweak(nxt[1].get("data", "")):
                                self._action_queue.get_nowait()
                            else:
                                break
                        body, markup = self._settings_panel()
                        self._edit_or_send(chat_id, msg_id, body, markup)
                    else:
                        self._handle_callback(payload)
            except Exception as e:
                self.engine.report_error("TelegramBot", str(e))

    def _poll_loop(self):
        # Clear any active webhook first (409 Conflict blocks getUpdates!)
        tg_api_call("deleteWebhook", {"drop_pending_updates": True}, timeout=8, channel="poll")
        self._send_startup_buttons()

        while not self.stop_event.is_set():
            ok, body = tg_api_call(
                "getUpdates",
                {
                    "offset": self.offset,
                    "timeout": 20,
                    "allowed_updates": ["message", "callback_query"],
                },
                timeout=26,
                channel="poll",
            )
            if not ok:
                if body.get("error_code") == 409:
                    tg_api_call("deleteWebhook", {"drop_pending_updates": False}, timeout=8, channel="poll")
                self.engine.tg_status = f"Bot Err: {str(body.get('description', ''))[:20]}"
                self.stop_event.wait(2.0)
                continue
            self.engine.tg_status = "TG Bot Active"
            for upd in body.get("result", []):
                self.offset = max(self.offset, upd["update_id"] + 1)
                if "message" in upd:
                    msg = upd["message"]
                    if str((msg.get("chat") or {}).get("id", "")) == str(TELEGRAM_CHAT_ID):
                        self._action_queue.put(("msg", msg))
                elif "callback_query" in upd:
                    cb = upd["callback_query"]
                    msg = cb.get("message") or {}
                    chat_id = str((msg.get("chat") or {}).get("id", ""))
                    from_id = str((cb.get("from") or {}).get("id", ""))
                    if chat_id != str(TELEGRAM_CHAT_ID) and from_id != str(TELEGRAM_CHAT_ID):
                        continue
                    data = cb.get("data", "")
                    # Dismiss spinner immediately for navigation/tweak/noop buttons
                    if data not in ("s:apply", "c:kill", "m:start", "m:stop", "m:report", "m:tempalert"):
                        threading.Thread(target=self._ack_fast, args=(cb.get("id"),), daemon=True).start()
                    if data != "s:noop":
                        self._action_queue.put(("cb", cb))


# ==========================================
# INTERACTIVE TERMINAL UI (FLICKER-FREE)
# ==========================================
def format_speed(spd):
    if spd >= 1e9:
        return f"{spd / 1e9:.2f} GH/s"
    if spd >= 1e6:
        return f"{spd / 1e6:.2f} MH/s"
    if spd >= 1e3:
        return f"{spd / 1e3:.2f} KH/s"
    return f"{spd:.0f} H/s"


def draw_centered(stdscr, y, text, attr=0):
    h, w = stdscr.getmaxyx()
    if w <= 1 or y < 0 or y >= h:
        return
    clipped = text[: w - 1]
    x = max(0, (w - len(clipped)) // 2)
    try:
        stdscr.addstr(y, x, clipped, attr)
    except curses.error:
        pass


_PERSIAN_KEY_MAP = {
    "ض": "q", "ق": "q",
    "ف": "t", "ت": "t",
    "پ": "m", "ئ": "m", "م": "m",
    "س": "s",
    "ک": "k",
    "غ": "y", "ی": "y",
    "د": "n",
    "ر": "r",
}


def read_normalized_key(stdscr, screen: str):
    try:
        ch = stdscr.get_wch()
    except curses.error:
        return None
    if isinstance(ch, int):
        if ch == curses.KEY_UP:
            return "UP"
        if ch == curses.KEY_DOWN:
            return "DOWN"
        if ch == curses.KEY_LEFT:
            return "LEFT"
        if ch == curses.KEY_RIGHT:
            return "RIGHT"
        if ch == curses.KEY_ENTER:
            return "ENTER"
        if ch == curses.KEY_RESIZE:
            return "RESIZE"
        if ch == 27:
            return "ESC"
        return None
    if ch in ("\n", "\r"):
        return "ENTER"
    if ch == "\x1b":
        return "ESC"
    if ch == "ن":
        return "n" if screen == "CLEANUP" else "k"
    low = ch.lower()
    return _PERSIAN_KEY_MAP.get(low, low)


def tui_main(stdscr):
    try:
        curses.set_escdelay(25)
    except AttributeError:
        pass
    curses.curs_set(0)
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_GREEN, -1)
    curses.init_pair(2, curses.COLOR_CYAN, -1)
    curses.init_pair(3, curses.COLOR_YELLOW, -1)
    curses.init_pair(4, curses.COLOR_BLACK, curses.COLOR_CYAN)
    curses.init_pair(5, curses.COLOR_RED, -1)

    stdscr.timeout(100)

    engine = MinerEngine()
    bot = TelegramBotController(engine)
    bot.start()

    screen = "MENU"  # MENU, MINING, SETTINGS, CLEANUP
    prev_screen = "MENU"
    menu_idx = 0
    menu_items = ["Start Mining", "Settings", "Wallet & Bot Config", "Close Extra Apps", "Exit"]

    modes = ["gpu", "cpu", "both"]
    set_idx = 0
    tmp_mode = engine.mode
    tmp_pow = engine.gpu_power.value
    tmp_cpu = engine.cpu_threads
    tmp_cpu_lim = engine.cpu_limit_pct.value
    tmp_gpu_lim = engine.gpu_limit_pct.value
    tmp_fan = engine.fan_percent
    tmp_tmax = engine.temp_max
    tmp_tcool = engine.temp_cool
    tmp_talert = engine.thermal_tg_alert
    notice = ""
    last_tg_notice = ""
    extra_apps = []

    max_cpus = engine.max_cpus
    temp_str, fan_str, cpu_temp_str = "N/A", "N/A", "N/A"
    cpu_pct_str = "N/A"
    ui_cpu_sampler = CpuUsageSampler()
    last_sensor_read = 0.0
    last_mining_draw = 0.0
    needs_redraw = True

    def enter_cleanup(from_screen):
        nonlocal screen, prev_screen, extra_apps, notice, needs_redraw
        prev_screen = from_screen
        worker_pids = [p.pid for p in engine.processes if p.pid]
        extra_apps = scan_extra_apps(extra_protected_pids=worker_pids)
        screen = "CLEANUP"
        needs_redraw = True

    try:
        while True:
            now = time.monotonic()

            if engine.ui_dirty:
                engine.ui_dirty = False
                if engine.ui_screen_hint:
                    screen = engine.ui_screen_hint
                    engine.ui_screen_hint = None
                if engine.tg_notice and engine.tg_notice != last_tg_notice:
                    last_tg_notice = engine.tg_notice
                    notice = engine.tg_notice
                needs_redraw = True

            if engine.has_won and screen != "MINING":
                screen = "MINING"
                needs_redraw = True

            if screen == "MINING":
                engine.check_solutions()
                if engine.tg_notice and engine.tg_notice != last_tg_notice:
                    last_tg_notice = engine.tg_notice
                    notice = engine.tg_notice
                    needs_redraw = True
                if now - last_sensor_read >= 1.0:
                    temp_str, fan_str = get_gpu_sensors()
                    cpu_temp_str = get_cpu_temp()
                    pct = ui_cpu_sampler.sample()
                    cpu_pct_str = f"{pct:.0f}%" if pct is not None else "N/A"
                    last_sensor_read = now
                if now - last_mining_draw >= 0.5:
                    needs_redraw = True

            # 1. Draw BEFORE waiting for input (eliminates flicker/blank frames)
            if needs_redraw:
                stdscr.erase()
                h, w = stdscr.getmaxyx()

                if screen == "MENU":
                    cy = max(2, h // 2 - 6)
                    tg_label = "TG: On" if (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID) else "TG: Off"
                    draw_centered(stdscr, cy, "=== BITCOIN SOLO MINER ===", curses.color_pair(2) | curses.A_BOLD)
                    draw_centered(stdscr, cy + 2, f"Wallet: {WALLET_ADDRESS}", curses.A_DIM)
                    draw_centered(stdscr, cy + 3, f"Pool: {POOL_HOST}:{POOL_PORT}  |  {tg_label}", curses.A_DIM)

                    for i, item in enumerate(menu_items):
                        attr = curses.color_pair(4) | curses.A_BOLD if i == menu_idx else curses.A_NORMAL
                        draw_centered(stdscr, cy + 5 + i, f"  {item}  ", attr)

                    if notice:
                        draw_centered(stdscr, h - 4, notice, curses.color_pair(3))
                    draw_centered(stdscr, h - 2, "[UP/DOWN] Navigate   [ENTER] Select   [K] Close Extra Apps   [Q] Quit", curses.A_DIM)

                elif screen == "MINING":
                    if engine.has_won and engine.win_info:
                        wi = engine.win_info
                        cy = max(2, h // 2 - 6)
                        draw_centered(stdscr, cy, "============================================", curses.color_pair(1) | curses.A_BOLD)
                        draw_centered(stdscr, cy + 1, "*** YOU WON! BLOCK FOUND! ***", curses.color_pair(1) | curses.A_BOLD)
                        draw_centered(stdscr, cy + 2, "Mining stopped automatically.", curses.color_pair(1) | curses.A_BOLD)
                        draw_centered(stdscr, cy + 3, "============================================", curses.color_pair(1) | curses.A_BOLD)
                        draw_centered(stdscr, cy + 5, f"Nonce: {wi['nonce']}  |  Job: {wi['job_id']}  |  Worker: {wi['worker']}", curses.color_pair(1))
                        draw_centered(stdscr, cy + 6, f"Mining Time: {wi['elapsed']}  |  Telegram: {engine.tg_status}", curses.color_pair(1))
                        draw_centered(stdscr, cy + 8, f"Wallet: {WALLET_ADDRESS}", curses.A_DIM)
                        draw_centered(stdscr, h - 2, "[M] Back to Menu   [Q] Quit", curses.A_DIM)
                    else:
                        stats = engine.get_worker_stats()
                        total_spd = sum(v["speed"] for v in stats.values())
                        uptime_str = format_duration(engine.get_uptime())
                        eta_str = format_duration(engine.get_next_report_eta())

                        cy = max(2, h // 2 - 7)
                        if engine.thermal_sleeping:
                            draw_centered(stdscr, cy, "THERMAL SLEEP ACTIVE (COOLING DOWN)...", curses.color_pair(3) | curses.A_BOLD)
                        else:
                            draw_centered(stdscr, cy, "MINING IN PROGRESS...", curses.color_pair(1) | curses.A_BOLD)
                        draw_centered(stdscr, cy + 2, f"TOTAL HASHRATE: {format_speed(total_spd)}", curses.color_pair(2) | curses.A_BOLD)
                        fan_mode_label = get_fan_label(engine.fan_percent)
                        cpu_tag = "1c" if engine.cpu_threads == 1 else f"{engine.cpu_threads}c"
                        draw_centered(
                            stdscr,
                            cy + 4,
                            f"Mode: {engine.mode.upper()} ({cpu_tag}@{engine.cpu_limit_pct.value}% / GPU@{engine.gpu_limit_pct.value}%)  |  Batch: 2^{engine.gpu_power.value}  |  GPU: {temp_str} (Fan {fan_mode_label}: {fan_str})  |  CPU: {cpu_pct_str} ({cpu_temp_str})",
                            curses.color_pair(3),
                        )
                        draw_centered(
                            stdscr,
                            cy + 5,
                            f"Uptime: {uptime_str}  |  Next TG: {eta_str}  |  Sleep: {engine.temp_max}C/{engine.temp_cool}C  |  {engine.tg_status}",
                            curses.A_DIM,
                        )
                        draw_centered(stdscr, cy + 6, f"Status: {engine.status_msg}  |  Blocks Found: {engine.blocks_found}", curses.A_DIM)

                        row = cy + 8
                        if stats:
                            draw_centered(stdscr, row, "--- Active Devices / Threads ---", curses.A_DIM)
                            row += 1
                            for w_name, info in sorted(stats.items())[: max(1, h - row - 4)]:
                                line = f"{w_name:<26} | Job: {info['job']} | Nonce: {info['nonce']} | {format_speed(info['speed'])}"
                                draw_centered(stdscr, row, line)
                                row += 1

                        if notice:
                            draw_centered(stdscr, h - 3, notice, curses.color_pair(3))
                        draw_centered(stdscr, h - 2, "[S] Settings   [K] Close Extra Apps   [T] Test TG   [M] Stop & Menu   [Q] Quit", curses.A_DIM)
                    last_mining_draw = now

                elif screen == "SETTINGS":
                    cy = max(2, h // 2 - 7)
                    draw_centered(stdscr, cy, "=== SETTINGS ===", curses.color_pair(2) | curses.A_BOLD)

                    fan_label = get_fan_label(tmp_fan)
                    cpu_label = "1 (Single-Core)" if tmp_cpu == 1 else f"{tmp_cpu} / {max_cpus} (Multi-Core)"
                    options = [
                        f"Mining Mode       : < {tmp_mode.upper()} >",
                        f"CPU Cores         : < {cpu_label} >",
                        f"CPU Usage Limit   : < {tmp_cpu_lim}% >",
                        f"GPU Batch Power   : < 2^{tmp_pow} ({1 << tmp_pow:,}) >",
                        f"GPU Usage Limit   : < {tmp_gpu_lim}% >",
                        f"GPU Fan Speed     : < {fan_label} >",
                        f"Max Temp (Sleep)  : < {tmp_tmax}C >",
                        f"Cool Temp (Wake)  : < {tmp_tcool}C >",
                        f"High-Temp TG Alert: < {'ON' if tmp_talert else 'OFF'} >",
                        "[ APPLY & RETURN ]",
                        "[ CANCEL ]",
                    ]

                    for i, opt in enumerate(options):
                        attr = curses.color_pair(4) | curses.A_BOLD if i == set_idx else curses.A_NORMAL
                        draw_centered(stdscr, cy + 2 + i, f"  {opt}  ", attr)

                    draw_centered(stdscr, h - 2, "[UP/DOWN] Select   [LEFT/RIGHT] Change Value   [ENTER] Apply", curses.A_DIM)

                elif screen == "CLEANUP":
                    cy = max(2, h // 2 - 6)
                    draw_centered(stdscr, cy, "=== CLOSE & KILL EXTRA APPS ===", curses.color_pair(5) | curses.A_BOLD)
                    draw_centered(stdscr, cy + 1, "Protected: OS, Desktop Shell, Terminal, Miner Workers", curses.A_DIM)

                    if not extra_apps:
                        draw_centered(stdscr, cy + 4, "No extra running apps found.", curses.color_pair(1) | curses.A_BOLD)
                        draw_centered(stdscr, h - 2, "[ENTER / ESC] Return", curses.A_DIM)
                    else:
                        total_procs = sum(len(a["pids"]) for a in extra_apps)
                        total_ram = sum(a["ram_mb"] for a in extra_apps)
                        draw_centered(
                            stdscr,
                            cy + 3,
                            f"Found {len(extra_apps)} app(s) ({total_procs} procs, ~{total_ram:.0f} MB RAM):",
                            curses.color_pair(3),
                        )
                        row = cy + 5
                        max_show = max(1, h - row - 4)
                        for app in extra_apps[:max_show]:
                            line = f"- {app['app']:<24} | {len(app['pids']):>2} proc(s) | {app['ram_mb']:>6.1f} MB"
                            draw_centered(stdscr, row, line)
                            row += 1
                        if len(extra_apps) > max_show:
                            draw_centered(stdscr, row, f"... and {len(extra_apps) - max_show} more app(s)", curses.A_DIM)

                        draw_centered(stdscr, h - 2, "[ENTER / Y] Close & Kill Now   [R] Refresh   [ESC / N] Cancel", curses.A_DIM)

                stdscr.noutrefresh()
                curses.doupdate()
                needs_redraw = False

            # 2. Wait for input AFTER frame is safely displayed
            key = read_normalized_key(stdscr, screen)
            if key is None:
                continue

            needs_redraw = True
            if key == "RESIZE":
                continue

            if screen == "MENU":
                if key == "UP":
                    menu_idx = (menu_idx - 1) % len(menu_items)
                elif key == "DOWN":
                    menu_idx = (menu_idx + 1) % len(menu_items)
                elif key == "ENTER":
                    if menu_idx == 0:
                        notice = ""
                        last_tg_notice = ""
                        engine.start()
                        temp_str, fan_str = get_gpu_sensors()
                        cpu_temp_str = get_cpu_temp()
                        last_sensor_read = time.monotonic()
                        screen = "MINING"
                    elif menu_idx == 1:
                        tmp_mode, tmp_pow, tmp_cpu, tmp_cpu_lim, tmp_gpu_lim, tmp_fan, tmp_tmax, tmp_tcool, tmp_talert = (
                            engine.mode,
                            engine.gpu_power.value,
                            engine.cpu_threads,
                            engine.cpu_limit_pct.value,
                            engine.gpu_limit_pct.value,
                            engine.fan_percent,
                            engine.temp_max,
                            engine.temp_cool,
                            engine.thermal_tg_alert,
                        )
                        set_idx = 0
                        screen = "SETTINGS"
                    elif menu_idx == 2:
                        bot.stop()
                        curses.endwin()
                        try:
                            new_cfg = run_setup_wizard(CONFIG, is_first_run=False)
                            save_config(new_cfg, CONFIG_FILE)
                            _TG_HTTP.reset()
                            engine.sync_from_config()
                            notice = f"Config saved to {os.path.basename(CONFIG_FILE)}"
                        except KeyboardInterrupt:
                            notice = "Config edit cancelled"
                        finally:
                            curses.reset_prog_mode()
                            curses.curs_set(0)
                            stdscr.clear()
                            stdscr.refresh()
                            bot = TelegramBotController(engine)
                            bot.start()
                    elif menu_idx == 3:
                        enter_cleanup("MENU")
                    elif menu_idx == 4:
                        break
                elif key == "k":
                    enter_cleanup("MENU")
                elif key == "q":
                    break

            elif screen == "MINING":
                if engine.has_won:
                    if key == "m":
                        engine.stop()
                        notice = ""
                        screen = "MENU"
                    elif key == "q":
                        break
                elif key == "s":
                    tmp_mode, tmp_pow, tmp_cpu, tmp_cpu_lim, tmp_gpu_lim, tmp_fan, tmp_tmax, tmp_tcool, tmp_talert = (
                        engine.mode,
                        engine.gpu_power.value,
                        engine.cpu_threads,
                        engine.cpu_limit_pct.value,
                        engine.gpu_limit_pct.value,
                        engine.fan_percent,
                        engine.temp_max,
                        engine.temp_cool,
                        engine.thermal_tg_alert,
                    )
                    set_idx = 0
                    notice = ""
                    screen = "SETTINGS"
                elif key == "k":
                    enter_cleanup("MINING")
                elif key == "t":
                    notice = "Sending Telegram test report..."
                    engine.tg_notice = notice
                    last_tg_notice = notice
                    threading.Thread(target=lambda: engine.send_status_report("Manual"), daemon=True).start()
                elif key == "m":
                    engine.stop()
                    notice = ""
                    screen = "MENU"
                elif key == "q":
                    break

            elif screen == "SETTINGS":
                if key == "UP":
                    set_idx = (set_idx - 1) % 11
                elif key == "DOWN":
                    set_idx = (set_idx + 1) % 11
                elif key == "LEFT":
                    if set_idx == 0:
                        tmp_mode = modes[(modes.index(tmp_mode) - 1) % len(modes)]
                    elif set_idx == 1:
                        tmp_cpu = max(1, tmp_cpu - 1)
                    elif set_idx == 2:
                        tmp_cpu_lim = max(10, tmp_cpu_lim - 10)
                    elif set_idx == 3:
                        tmp_pow = max(16, tmp_pow - 1)
                    elif set_idx == 4:
                        tmp_gpu_lim = max(10, tmp_gpu_lim - 10)
                    elif set_idx == 5:
                        tmp_fan = step_fan_percent(tmp_fan, -5)
                    elif set_idx == 6:
                        tmp_tmax = max(55, tmp_tmax - 5)
                        if tmp_tcool >= tmp_tmax:
                            tmp_tcool = max(35, tmp_tmax - 5)
                    elif set_idx == 7:
                        tmp_tcool = max(35, tmp_tcool - 5)
                    elif set_idx == 8:
                        tmp_talert = not tmp_talert
                elif key == "RIGHT":
                    if set_idx == 0:
                        tmp_mode = modes[(modes.index(tmp_mode) + 1) % len(modes)]
                    elif set_idx == 1:
                        tmp_cpu = min(max_cpus, tmp_cpu + 1)
                    elif set_idx == 2:
                        tmp_cpu_lim = min(100, tmp_cpu_lim + 10)
                    elif set_idx == 3:
                        tmp_pow = min(26, tmp_pow + 1)
                    elif set_idx == 4:
                        tmp_gpu_lim = min(100, tmp_gpu_lim + 10)
                    elif set_idx == 5:
                        tmp_fan = step_fan_percent(tmp_fan, 5)
                    elif set_idx == 6:
                        tmp_tmax = min(95, tmp_tmax + 5)
                    elif set_idx == 7:
                        tmp_tcool = min(tmp_tmax - 5, tmp_tcool + 5)
                    elif set_idx == 8:
                        tmp_talert = not tmp_talert
                elif key == "ENTER":
                    if set_idx == 9:
                        notice = engine.apply_settings(
                            tmp_mode, tmp_pow, tmp_cpu, tmp_fan,
                            cpu_lim=tmp_cpu_lim, gpu_lim=tmp_gpu_lim,
                            temp_max=tmp_tmax, temp_cool=tmp_tcool,
                            thermal_tg_alert=tmp_talert,
                        )
                        screen = "MINING" if engine.is_running else "MENU"
                    elif set_idx == 10:
                        screen = "MINING" if engine.is_running else "MENU"
                elif key == "ESC":
                    screen = "MINING" if engine.is_running else "MENU"

            elif screen == "CLEANUP":
                if not extra_apps:
                    if key in ("ENTER", "ESC", "n", "q"):
                        screen = prev_screen
                else:
                    if key in ("ENTER", "y"):
                        killed_procs, freed_mb = kill_extra_apps(extra_apps)
                        notice = f"Closed {len(extra_apps)} app(s) ({killed_procs} procs), freed ~{freed_mb:.0f} MB"
                        extra_apps = []
                        screen = prev_screen
                    elif key == "r":
                        enter_cleanup(prev_screen)
                    elif key in ("ESC", "n"):
                        screen = prev_screen
    finally:
        bot.stop()
        engine.stop()
        if engine.fan_percent != 0:
            set_gpu_fan_percent(0)


def _prompt_str(label: str, default: str = "", required: bool = False, allow_clear: bool = False) -> str:
    while True:
        hints = []
        if default:
            hints.append(f"default: {default}")
        elif not required:
            hints.append("optional, Enter to skip")
        if allow_clear and default:
            hints.append("'-' to clear")
        suffix = f" [{' | '.join(hints)}]" if hints else ""
        val = input(f"{label}{suffix}: ").strip()
        if allow_clear and val == "-":
            return ""
        if not val:
            if default:
                return default
            if not required:
                return ""
            print("  ! This field is required.")
            continue
        return val


def _prompt_int(label: str, default: int, lo: int, hi: int) -> int:
    while True:
        raw = input(f"{label} ({lo}-{hi}) [{default}]: ").strip()
        if not raw:
            return default
        try:
            num = int(raw)
        except ValueError:
            print(f"  ! Please enter a valid integer between {lo} and {hi}.")
            continue
        if num < lo or num > hi:
            print(f"  ! Value must be between {lo} and {hi}.")
            continue
        return num


def _prompt_choice(label: str, default: str, choices: tuple[str, ...]) -> str:
    opts = "/".join(choices)
    while True:
        raw = input(f"{label} ({opts}) [{default}]: ").strip().lower()
        if not raw:
            return default
        if raw in choices:
            return raw
        print(f"  ! Choose one of: {opts}")


def _prompt_yes_no(label: str, default_yes: bool = False) -> bool:
    hint = "Y/n" if default_yes else "y/N"
    while True:
        raw = input(f"{label} [{hint}]: ").strip().lower()
        if not raw:
            return default_yes
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("  ! Please enter y or n.")


def run_setup_wizard(base_cfg: dict | None = None, is_first_run: bool = True) -> dict:
    cfg = normalize_config(base_cfg if base_cfg is not None else get_default_config())
    max_cpus = max(1, multiprocessing.cpu_count())

    print()
    print("=" * 56)
    if is_first_run:
        print("  BITCOIN SOLO MINER - FIRST-TIME SETUP")
    else:
        print("  BITCOIN SOLO MINER - CONFIGURATION SETUP")
    print("=" * 56)
    print(f"Config file: {CONFIG_FILE}")
    print("Press Enter to accept/keep the value in [brackets].")
    print()

    cfg["wallet_address"] = _prompt_str("1. Bitcoin Wallet Address", cfg["wallet_address"], required=True)
    cfg["telegram_bot_token"] = _prompt_str("2. Telegram Bot Token", cfg["telegram_bot_token"], allow_clear=True)
    if cfg["telegram_bot_token"]:
        cfg["telegram_chat_id"] = _prompt_str("3. Telegram Chat ID", cfg["telegram_chat_id"], allow_clear=True)
        if not cfg["telegram_chat_id"]:
            print("  ! Note: Telegram Chat ID is empty; Telegram bot will stay disabled until set.")
    else:
        cfg["telegram_chat_id"] = _prompt_str("3. Telegram Chat ID (optional)", cfg["telegram_chat_id"], allow_clear=True)

    print()
    if _prompt_yes_no("Customize Pool, Mining, Thermal & Log settings?", default_yes=True):
        print("\n--- Pool & Telegram Network ---")
        cfg["pool_host"] = _prompt_str("Pool Host", cfg["pool_host"], required=True)
        cfg["pool_port"] = _prompt_int("Pool Port", cfg["pool_port"], 1, 65535)
        cfg["pool_password"] = _prompt_str("Pool Password", cfg["pool_password"], allow_clear=True)
        cfg["telegram_proxy"] = _prompt_str("Telegram Proxy (host:port)", cfg["telegram_proxy"], allow_clear=True)
        cfg["report_interval_sec"] = _prompt_int("Telegram/Log Report Interval (seconds)", cfg["report_interval_sec"], 10, 86400 * 30)

        print("\n--- Mining & Hardware ---")
        cfg["mode"] = _prompt_choice("Mining Mode", cfg["mode"], ("gpu", "cpu", "both"))
        cfg["cpu_threads"] = _prompt_int("CPU Threads", cfg["cpu_threads"], 1, max_cpus)
        cfg["cpu_limit_pct"] = _prompt_int("CPU Usage Limit %", cfg["cpu_limit_pct"], 10, 100)
        cfg["gpu_power"] = _prompt_int("GPU Batch Power (2^N)", cfg["gpu_power"], 16, 26)
        cfg["gpu_limit_pct"] = _prompt_int("GPU Usage Limit %", cfg["gpu_limit_pct"], 10, 100)

        cur_fan = "auto" if cfg["fan_percent"] == 0 else str(cfg["fan_percent"])
        fan_in = _prompt_str("GPU Fan Speed (auto/quiet/medium/full or 20-100)", cur_fan)
        cfg["fan_percent"] = parse_fan_value(fan_in)

        cfg["temp_max"] = _prompt_int("Thermal Sleep Max Temp (C)", cfg["temp_max"], 55, 95)
        default_cool = min(cfg["temp_cool"], cfg["temp_max"] - 5)
        cfg["temp_cool"] = _prompt_int("Thermal Resume Cool Temp (C)", max(35, default_cool), 35, cfg["temp_max"] - 5)
        cfg["thermal_tg_alert"] = _prompt_yes_no("Send Telegram alert on high temperature?", default_yes=cfg["thermal_tg_alert"])

        print("\n--- Logging ---")
        cfg["log_file"] = _prompt_str("Stats Log File", cfg["log_file"], required=True)

        if _prompt_yes_no("Customize advanced runtime variables (RUSTICL_ENABLE, buffer, cooldowns)?", default_yes=False):
            cfg["rusticl_enable"] = _prompt_str("RUSTICL_ENABLE", cfg["rusticl_enable"], allow_clear=True)
            cfg["shared_job_bytes"] = _prompt_int("Shared Job Buffer Bytes", cfg["shared_job_bytes"], 4096, 1048576)
            cfg["error_report_cooldown_sec"] = _prompt_int("Error Telegram Cooldown (sec)", cfg["error_report_cooldown_sec"], 0, 86400)
            cfg["thermal_tg_cooldown_sec"] = _prompt_int("Thermal Telegram Cooldown (sec)", cfg["thermal_tg_cooldown_sec"], 0, 86400)

    normalized = normalize_config(cfg)
    print(f"\nSaving configuration to {CONFIG_FILE} ...")
    return normalized


def ensure_config_ready(force_setup: bool = False):
    exists = os.path.exists(CONFIG_FILE)
    loaded = None
    corrupt = False
    if exists:
        try:
            loaded, _ = load_config(CONFIG_FILE)
        except Exception as e:
            corrupt = True
            print(f"Error reading {CONFIG_FILE}: {e}")

    if corrupt:
        if _prompt_yes_no("Backup corrupted config.json and run setup wizard?", default_yes=True):
            bak_path = f"{CONFIG_FILE}.bak.{int(time.time())}"
            try:
                os.replace(CONFIG_FILE, bak_path)
                print(f"Backed up old file to {bak_path}")
            except OSError:
                pass
            loaded = get_default_config()
            force_setup = True
            exists = False
        else:
            sys.exit(1)

    needs_first_run = (not exists) or (not loaded.get("wallet_address"))
    if force_setup or needs_first_run:
        try:
            new_cfg = run_setup_wizard(loaded, is_first_run=needs_first_run)
            save_config(new_cfg, CONFIG_FILE)
            print("Configuration saved successfully!")
            if sys.stdin.isatty():
                input("Press Enter to launch Miner...")
        except KeyboardInterrupt:
            print("\nSetup cancelled.")
            sys.exit(1)
    else:
        apply_config(loaded)


def main():
    global CONFIG_FILE
    parser = argparse.ArgumentParser(description="Bitcoin Solo Miner (GPU + CPU + Telegram Remote)")
    parser.add_argument("--config", default=None, help="Path to config.json (default: ./config.json)")
    parser.add_argument("--setup", action="store_true", help="Run interactive configuration setup before starting")
    args = parser.parse_args()

    if args.config:
        CONFIG_FILE = os.path.abspath(args.config)
        os.environ["MINER_CONFIG_FILE"] = CONFIG_FILE

    ensure_config_ready(force_setup=args.setup)
    curses.wrapper(tui_main)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
