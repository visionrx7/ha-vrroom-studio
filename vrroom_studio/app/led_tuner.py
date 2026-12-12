import asyncio
import base64
import json
import logging
import os
import pty
import select
import shlex
import struct
import tempfile
import subprocess
import time
import zlib
from pathlib import Path
from typing import Any

import aiohttp
import numpy as np

logger = logging.getLogger("vrroom_studio.led_tuner")

LUT_SINGLE_BLOCK_BYTES = 256 * 256 * 256 * 3  # 50,331,648 bytes
LUT_FULL_FILE_BYTES = LUT_SINGLE_BLOCK_BYTES * 3  # 150,994,944 bytes (Block 0 RGB HDR, Block 1 YUV HDR, Block 2 YUV SDR)

TRAINING_HUES = [
    {"id": "hue_0",   "deg": 0,   "name": "Hue 0 Red",       "swatch": "#ff0000", "default_rgb": [1.00, 0.00, 0.00]},
    {"id": "hue_30",  "deg": 30,  "name": "Hue 30 Orange",   "swatch": "#ff8000", "default_rgb": [1.00, 0.42, 0.00]},
    {"id": "hue_60",  "deg": 60,  "name": "Hue 60 Yellow",   "swatch": "#ffff00", "default_rgb": [1.00, 0.85, 0.00]},
    {"id": "hue_90",  "deg": 90,  "name": "Hue 90 Lime",     "swatch": "#80ff00", "default_rgb": [0.52, 1.00, 0.00]},
    {"id": "hue_120", "deg": 120, "name": "Hue 120 Green",   "swatch": "#00ff00", "default_rgb": [0.00, 1.00, 0.00]},
    {"id": "hue_150", "deg": 150, "name": "Hue 150 Clover",  "swatch": "#00ff80", "default_rgb": [0.00, 1.00, 0.45]},
    {"id": "hue_180", "deg": 180, "name": "Hue 180 Cyan",    "swatch": "#00ffff", "default_rgb": [0.00, 0.95, 0.95]},
    {"id": "hue_210", "deg": 210, "name": "Hue 210 Aqua",    "swatch": "#0080ff", "default_rgb": [0.00, 0.48, 1.00]},
    {"id": "hue_240", "deg": 240, "name": "Hue 240 Blue",    "swatch": "#0000ff", "default_rgb": [0.00, 0.00, 1.00]},
    {"id": "hue_270", "deg": 270, "name": "Hue 270 Purple",  "swatch": "#8000ff", "default_rgb": [0.50, 0.00, 1.00]},
    {"id": "hue_300", "deg": 300, "name": "Hue 300 Magenta", "swatch": "#ff00ff", "default_rgb": [1.00, 0.00, 0.88]},
    {"id": "hue_330", "deg": 330, "name": "Hue 330 Rose",    "swatch": "#ff0080", "default_rgb": [1.00, 0.00, 0.42]},
    {"id": "white",   "deg": -1,  "name": "White (D65)",     "swatch": "#ffffff", "default_rgb": [1.00, 0.79, 0.76]},
]

DEFAULT_DIODES = [
    {
        "id": "ch1",
        "name": "Ch 1: Red (625nm)",
        "wavelength_nm": 625,
        "color_hex": "#ff2424",
        "enabled": True,
        "hw_rgb_weights": [1.0, 0.0, 0.0],
        "curve_points": [0, 22, 58, 128, 255],
    },
    {
        "id": "ch2",
        "name": "Ch 2: Green (525nm)",
        "wavelength_nm": 525,
        "color_hex": "#00e640",
        "enabled": True,
        "hw_rgb_weights": [0.0, 1.0, 0.0],
        "curve_points": [0, 18, 48, 118, 255],
    },
    {
        "id": "ch3",
        "name": "Ch 3: Blue (470nm)",
        "wavelength_nm": 470,
        "color_hex": "#2979ff",
        "enabled": True,
        "hw_rgb_weights": [0.0, 0.0, 1.0],
        "curve_points": [0, 20, 52, 122, 255],
    },
    {
        "id": "ch4",
        "name": "Ch 4: Amber (590nm)",
        "wavelength_nm": 590,
        "color_hex": "#ffaa00",
        "enabled": False,
        "hw_rgb_weights": [1.0, 0.55, 0.0],
        "curve_points": [0, 20, 55, 125, 255],
    },
    {
        "id": "ch5",
        "name": "Ch 5: Cyan Diode (490nm)",
        "wavelength_nm": 490,
        "color_hex": "#00e5ff",
        "enabled": False,
        "hw_rgb_weights": [0.0, 0.82, 1.0],
        "curve_points": [0, 20, 55, 125, 255],
    },
    {
        "id": "ch6",
        "name": "Ch 6: Warm / Neutral White Die",
        "wavelength_nm": 555,
        "color_hex": "#fff4e0",
        "enabled": False,
        "hw_rgb_weights": [1.0, 0.82, 0.76],
        "curve_points": [0, 20, 55, 125, 255],
    },
]

DEFAULT_TABLE_TRIMS = {
    "block_2_yuv_sdr": {
        "label": "Table 2: YUV SDR (YUYV / NV12)",
        "lightness": 1.00,
        "chroma": 1.00,
        "hue_deg": 0.0,
        "gamma": 1.00,
    },
    "block_1_yuv_hdr": {
        "label": "Table 1: YUV HDR (YUYV / NV12)",
        "lightness": 1.00,
        "chroma": 1.00,
        "hue_deg": 0.0,
        "gamma": 1.00,
    },
    "block_0_rgb_hdr": {
        "label": "Table 0: RGB / MJPEG HDR & PicCap",
        "lightness": 1.00,
        "chroma": 1.00,
        "hue_deg": 0.0,
        "gamma": 1.00,
    },
}


def apply_oklch_trim_srgb01(
    rgb01: np.ndarray,
    lightness_scale: float = 1.0,
    chroma_scale: float = 1.0,
    hue_deg: float = 0.0,
    gamma: float = 1.0,
) -> np.ndarray:
    """Vectorized Björn Ottosson OKLab/OKLCH perceptual transform on sRGB [0..1] arrays of any shape (..., 3)."""
    if (
        abs(lightness_scale - 1.0) < 1e-4
        and abs(chroma_scale - 1.0) < 1e-4
        and abs(hue_deg) < 1e-3
        and abs(gamma - 1.0) < 1e-4
    ):
        return np.clip(rgb01, 0.0, 1.0).astype(np.float32)

    c = np.clip(rgb01, 0.0, 1.0).astype(np.float32)
    lin = np.where(
        c <= np.float32(0.04045),
        c * np.float32(1.0 / 12.92),
        np.power((c + np.float32(0.055)) * np.float32(1.0 / 1.055), np.float32(2.4)),
    )

    r = lin[..., 0]
    g = lin[..., 1]
    b = lin[..., 2]

    l_lms = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m_lms = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s_lms = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b

    l_ = np.cbrt(np.maximum(l_lms, 0.0))
    m_ = np.cbrt(np.maximum(m_lms, 0.0))
    s_ = np.cbrt(np.maximum(s_lms, 0.0))

    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    oa = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    ob = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_

    if abs(gamma - 1.0) >= 1e-4:
        L = np.power(np.clip(L, 0.0, 1.0), np.float32(1.0 / max(0.25, float(gamma))))
    L = np.clip(L * np.float32(lightness_scale), 0.0, 1.0)

    C = np.hypot(oa, ob) * np.float32(max(0.0, float(chroma_scale)))
    h = np.arctan2(ob, oa) + np.float32(np.deg2rad(float(hue_deg)))

    oa_new = C * np.cos(h)
    ob_new = C * np.sin(h)

    pole_mask = (L <= 1e-5) | (L >= 0.9999)
    oa_new = np.where(pole_mask, 0.0, oa_new)
    ob_new = np.where(pole_mask, 0.0, ob_new)

    l_n = L + 0.3963377774 * oa_new + 0.2158037573 * ob_new
    m_n = L - 0.1055613458 * oa_new - 0.0638541728 * ob_new
    s_n = L - 0.0894841775 * oa_new - 1.2914855480 * ob_new

    l3 = l_n * l_n * l_n
    m3 = m_n * m_n * m_n
    s3 = s_n * s_n * s_n

    r_lin = +4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3
    g_lin = -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3
    b_lin = -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3

    lin_out = np.clip(np.stack([r_lin, g_lin, b_lin], axis=-1), 0.0, 1.0)
    srgb_out = np.where(
        lin_out <= np.float32(0.0031308),
        np.float32(12.92) * lin_out,
        np.float32(1.055) * np.power(lin_out, np.float32(1.0 / 2.4)) - np.float32(0.055),
    )
    return np.clip(srgb_out, 0.0, 1.0).astype(np.float32)


def evaluate_pchip_256(y_knots: list[float]) -> np.ndarray:
    """Monotonic Cubic Hermite Spline (PCHIP) through 5 knots at x=[0, 64, 128, 192, 255] -> uint8[256]."""
    xs = np.array([0.0, 64.0, 128.0, 192.0, 255.0], dtype=np.float64)
    ys = np.clip(np.array(y_knots[:5], dtype=np.float64), 0.0, 255.0)
    for i in range(1, 5):
        if ys[i] < ys[i - 1]:
            ys[i] = ys[i - 1]

    h = np.diff(xs)
    delta = np.diff(ys) / h
    d = np.zeros_like(ys)

    for k in range(1, 4):
        if delta[k - 1] * delta[k] > 0:
            w1 = 2.0 * h[k] + h[k - 1]
            w2 = h[k] + 2.0 * h[k - 1]
            d[k] = (w1 + w2) / (w1 / delta[k - 1] + w2 / delta[k])
        else:
            d[k] = 0.0

    d[0] = ((2.0 * h[0] + h[1]) * delta[0] - h[0] * delta[1]) / (h[0] + h[1])
    if d[0] * delta[0] <= 0:
        d[0] = 0.0
    elif abs(d[0]) > 3.0 * abs(delta[0]):
        d[0] = 3.0 * delta[0]

    d[4] = ((2.0 * h[3] + h[2]) * delta[3] - h[3] * delta[2]) / (h[3] + h[2])
    if d[4] * delta[3] <= 0:
        d[4] = 0.0
    elif abs(d[4]) > 3.0 * abs(delta[3]):
        d[4] = 3.0 * delta[3]

    x_eval = np.arange(256, dtype=np.float64)
    out = np.zeros(256, dtype=np.float64)
    for seg in range(4):
        mask = (x_eval >= xs[seg]) & (x_eval <= xs[seg + 1])
        s = (x_eval[mask] - xs[seg]) / h[seg]
        h00 = 2 * s**3 - 3 * s**2 + 1
        h10 = s**3 - 2 * s**2 + s
        h01 = -2 * s**3 + 3 * s**2
        h11 = s**3 - s**2
        out[mask] = (
            h00 * ys[seg]
            + h10 * h[seg] * d[seg]
            + h01 * ys[seg + 1]
            + h11 * h[seg] * d[seg + 1]
        )
    return np.clip(np.rint(out), 0, 255).astype(np.uint8)


def encode_rgb_png_base64(rgb_array: np.ndarray) -> str:
    height, width, _ = rgb_array.shape
    raw_rows = b"".join(b"\x00" + rgb_array[y].tobytes() for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw_rows, 6))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png_bytes).decode("ascii")


def _pty_exec_sync(cmd: list[str], password: str, timeout: float) -> tuple[int, str]:
    """Executes ssh/scp non-interactively using OpenSSH's native SSH_ASKPASS_REQUIRE=force (bypasses Docker /dev/tty limits!)."""
    askpass_fd, askpass_path = tempfile.mkstemp(prefix="vrroom_askpass_", suffix=".sh")
    try:
        script_bytes = b"#!/bin/sh\nprintf '%s\\n' \"$VRROOM_SSH_PW\"\n"
        os.write(askpass_fd, script_bytes)
        os.close(askpass_fd)
        askpass_fd = -1
        os.chmod(askpass_path, 0o700)

        env = os.environ.copy()
        env["VRROOM_SSH_PW"] = password or ""
        env["SSH_ASKPASS"] = askpass_path
        env["SSH_ASKPASS_REQUIRE"] = "force"
        env["DISPLAY"] = "vrroom:0"

        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            close_fds=True,
            start_new_session=True,
        )
        try:
            out_b, err_b = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return 124, f"Command timed out after {int(timeout)}s"

        raw = (out_b.decode("utf-8", errors="replace") + "\n" + err_b.decode("utf-8", errors="replace")).strip()
        cleaned_lines = [
            ln.strip("\r")
            for ln in raw.splitlines()
            if not ln.strip().startswith("Warning: Permanently added")
        ]
        return int(proc.returncode or 0), "\n".join(cleaned_lines).strip()
    finally:
        if askpass_fd != -1:
            try:
                os.close(askpass_fd)
            except OSError:
                pass
        try:
            os.unlink(askpass_path)
        except OSError:
            pass


def build_standalone_3block_base(hdr_boost: float = 1.00) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    r, g, b = np.meshgrid(
        np.arange(256, dtype=np.float32),
        np.arange(256, dtype=np.float32),
        np.arange(256, dtype=np.float32),
        indexing="ij",
    )
    rgb_hdr = np.stack([r, g, b], axis=-1) / 255.0
    rgb_hdr = np.clip((rgb_hdr ** (1.0 / max(0.3, hdr_boost))) * 255.0, 0, 255).astype(np.uint8)

    y_val, u_val, v_val = r, g - 128.0, b - 128.0
    y_lim = np.clip((y_val - 16.0) * (255.0 / 219.0), 0.0, 255.0)

    r_sdr = y_lim + 1.5748 * v_val
    g_sdr = y_lim - 0.1873 * u_val - 0.4681 * v_val
    b_sdr = y_lim + 1.8556 * u_val
    yuv_sdr = np.clip(np.rint(np.stack([r_sdr, g_sdr, b_sdr], axis=-1)), 0, 255).astype(np.uint8)

    y_norm = np.clip(y_lim / 255.0, 0.0, 1.0)
    y_lifted = (y_norm ** (1.0 / max(1.0, hdr_boost * 1.15))) * 255.0
    r_hdr = y_lifted + 1.4746 * v_val * 1.12
    g_hdr = y_lifted - 0.1645 * u_val * 1.12 - 0.5713 * v_val * 1.12
    b_hdr = y_lifted + 1.8814 * u_val * 1.12
    yuv_hdr = np.clip(np.rint(np.stack([r_hdr, g_hdr, b_hdr], axis=-1)), 0, 255).astype(np.uint8)

    return rgb_hdr.reshape(-1, 3), yuv_hdr.reshape(-1, 3), yuv_sdr.reshape(-1, 3)



ADDON_OPTIONS_PATH = Path("/data/options.json")


def read_addon_hyperhdr_options(options_path: Path = ADDON_OPTIONS_PATH) -> dict[str, Any]:
    """Reads the `hyperhdr` section from Home Assistant's /data/options.json with env-var fallbacks."""
    raw_sec: dict[str, Any] = {}
    if options_path.exists():
        try:
            parsed = json.loads(options_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict) and isinstance(parsed.get("hyperhdr"), dict):
                raw_sec = parsed["hyperhdr"]
        except Exception as exc:
            logger.debug("Could not read /data/options.json hyperhdr section: %s", exc)

    def _clean_str(val: Any, env_key: str, default: str = "") -> str:
        v = raw_sec.get(val) if isinstance(val, str) and val in raw_sec else None
        if v is None or str(v).strip().lower() == "null":
            ev = os.getenv(env_key, "")
            if ev and ev.strip().lower() != "null":
                return ev.strip()
            return default
        return str(v).strip()

    def _clean_int(key: str, env_key: str, default: int) -> int:
        v = raw_sec.get(key)
        if v is not None and str(v).strip().lower() != "null":
            try:
                return int(v)
            except (TypeError, ValueError):
                pass
        ev = os.getenv(env_key, "")
        if ev and ev.strip().lower() != "null":
            try:
                return int(ev.strip())
            except ValueError:
                pass
        return default

    return {
        "hyperhdr_name": _clean_str("name", "HYPERHDR_NAME", "Pi 3B") or "Pi 3B",
        "hyperhdr_host": _clean_str("host", "HYPERHDR_HOST", "192.168.1.145") or "192.168.1.145",
        "hyperhdr_rpc_port": _clean_int("rpc_port", "HYPERHDR_RPC_PORT", 8090),
        "pi_service_mode": _clean_str("service_mode", "HYPERHDR_SERVICE_MODE", "trixie_root") or "trixie_root",
        "pi_lut_path": _clean_str("lut_path", "HYPERHDR_LUT_PATH", ""),
        "pi_ssh_port": _clean_int("ssh_port", "HYPERHDR_SSH_PORT", 22),
        "pi_ssh_user": _clean_str("ssh_user", "HYPERHDR_SSH_USER", "root") or "root",
        "pi_ssh_password": str(raw_sec.get("ssh_password") if raw_sec.get("ssh_password") not in (None, "null") else os.getenv("HYPERHDR_SSH_PASSWORD", "") or ""),
    }


class NonlinearLedTuner:
    """Nonlinear Emitter Curve + 30-Degree Hue Spectrum + Per-Table OKLCH Trainer & 3D LUT Compiler for HyperHDR."""

    def __init__(self, storage_dir: Path, options_path: Path = ADDON_OPTIONS_PATH):
        self.storage_dir = storage_dir
        self.options_path = options_path
        self.profile_path = storage_dir / "nonlinear_color_profile.json"
        self.base_lut_cache = storage_dir / "pi_base_lut_lin_tables.3d"
        self.compiled_lut_path = storage_dir / "lut_lin_tables.3d"
        self._lock = asyncio.Lock()
        self._tmp_pull_path = storage_dir / "tmp_pull_lut.3d"
        self.job: dict[str, Any] = {"running": False, "done": False, "ok": True, "kind": "", "detail": "", "progress_pct": None}

        addon_defaults = read_addon_hyperhdr_options(self.options_path)

        self.profile: dict[str, Any] = {
            "hyperhdr_name": addon_defaults["hyperhdr_name"],
            "hyperhdr_host": addon_defaults["hyperhdr_host"],
            "hyperhdr_rpc_port": addon_defaults["hyperhdr_rpc_port"],
            "pi_ssh_port": addon_defaults["pi_ssh_port"],
            "pi_ssh_user": addon_defaults["pi_ssh_user"],
            "pi_ssh_password": addon_defaults["pi_ssh_password"],
            "pi_service_mode": addon_defaults["pi_service_mode"],
            "pi_lut_path": addon_defaults["pi_lut_path"] or "/root/.config/HyperHDR/lut_lin_tables.3d",
            "hdr_luminance_boost": 1.00,
            "auto_push_swatch": True,
            "auto_sync_hyperhdr_hdr": False,
            "hdr_paper_white_nits": 203,
            "active_table_key": "block_2_yuv_sdr",
            "table_trims": {
                k: dict(v) for k, v in DEFAULT_TABLE_TRIMS.items()
            },
            "swatch_oklch": {
                item["id"]: {"l": 1.00, "c": 1.00, "h": 0.0}
                for item in TRAINING_HUES
            },
            "diodes": [
                {
                    **d,
                    "hw_rgb_weights": list(d["hw_rgb_weights"]),
                    "curve_points": list(d["curve_points"]),
                }
                for d in DEFAULT_DIODES
            ],
            "palette": {
                item["id"]: list(item["default_rgb"]) + [0.0, 0.0, 0.0]
                for item in TRAINING_HUES
            },
            "_last_addon_hyperhdr": dict(addon_defaults),
        }
        self.status: dict[str, Any] = {
            "rpc_connected": False,
            "led_count": 0,
            "hdr_tone_mapping": False,
            "has_base_lut": self.base_lut_cache.exists(),
            "detected_lut_path": "/root/.config/HyperHDR/lut_lin_tables.3d",
            "last_msg": "",
            "compiling": False,
            "test_frame_active": False,
        }
        self.patterns_dir = storage_dir / "test_patterns"
        self.patterns_dir.mkdir(parents=True, exist_ok=True)
        self.share_patterns_dir = Path("/share/vrroom_test_patterns")
        try:
            self.share_patterns_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self._load()
        try:
            self.ensure_builtin_test_patterns()
        except Exception as exc:
            logger.warning("Could not generate builtin test patterns: %s", exc)

    def _load(self):
        addon_cfg = read_addon_hyperhdr_options(self.options_path)
        prev_addon: dict[str, Any] | None = None
        dirty = False

        if self.profile_path.exists():
            try:
                saved = json.loads(self.profile_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    if isinstance(saved.get("_last_addon_hyperhdr"), dict):
                        prev_addon = saved["_last_addon_hyperhdr"]
                    for k, v in saved.items():
                        if k == "table_trims" and isinstance(v, dict):
                            for tk, tv in DEFAULT_TABLE_TRIMS.items():
                                self.profile["table_trims"][tk] = {**tv, **v.get(tk, {})}
                        elif k == "swatch_oklch" and isinstance(v, dict):
                            for item in TRAINING_HUES:
                                hid = item["id"]
                                self.profile["swatch_oklch"][hid] = {
                                    "l": 1.0, "c": 1.0, "h": 0.0, **v.get(hid, {})
                                }
                        elif k != "pi_ssh_password" or v:
                            self.profile[k] = v
            except Exception as exc:
                logger.warning("Could not load nonlinear color profile: %s", exc)

        # Synchronize any fields modified in Home Assistant's Add-on Configuration tab
        factory_defaults = {
            "hyperhdr_name": "Pi 3B",
            "hyperhdr_host": "192.168.1.145",
            "hyperhdr_rpc_port": 8090,
            "pi_service_mode": "trixie_root",
            "pi_lut_path": "",
            "pi_ssh_port": 22,
            "pi_ssh_user": "root",
            "pi_ssh_password": "",
        }
        for key, new_val in addon_cfg.items():
            if prev_addon is None:
                if not self.profile.get(key):
                    if new_val != "":
                        self.profile[key] = new_val
                        dirty = True
                elif new_val != "" and new_val != factory_defaults.get(key):
                    self.profile[key] = new_val
                    dirty = True
            else:
                if prev_addon.get(key) != new_val:
                    if key == "pi_ssh_password" and new_val == "":
                        pass
                    elif key == "pi_lut_path" and new_val == "" and self.profile.get("pi_service_mode") != "custom":
                        pass
                    else:
                        self.profile[key] = new_val
                        dirty = True

        if not self.profile.get("hyperhdr_name"):
            self.profile["hyperhdr_name"] = addon_cfg["hyperhdr_name"] or "Pi 3B"
            dirty = True

        if self.profile.get("pi_service_mode") in ("trixie_root", "trixie_user", "root", "user"):
            self.profile["pi_lut_path"] = self.resolve_target_lut_path()

        if self.profile.get("_last_addon_hyperhdr") != addon_cfg:
            self.profile["_last_addon_hyperhdr"] = dict(addon_cfg)
            dirty = True

        if dirty and self.storage_dir.exists():
            try:
                self.profile_path.write_text(json.dumps(self.profile, indent=2), encoding="utf-8")
            except Exception:
                pass

        self.status["has_base_lut"] = self.base_lut_cache.exists()
        self.status["detected_lut_path"] = self.resolve_target_lut_path()
        dev_name = self.profile.get("hyperhdr_name", "Pi 3B")
        host = self.profile.get("hyperhdr_host", "192.168.1.145")
        rpc_port = self.profile.get("hyperhdr_rpc_port", 8090)
        self.status["last_msg"] = (
            f"Ready — Target: {dev_name} ({host}:{rpc_port} -> {self.status['detected_lut_path']}). "
            f"Click 'Connect HyperHDR ({rpc_port})' or 'Test SSH'."
        )

    def resolve_target_lut_path(self) -> str:
        mode = str(self.profile.get("pi_service_mode", "trixie_root")).strip().lower()
        user = str(self.profile.get("pi_ssh_user", "pi")).strip() or "pi"
        if mode == "trixie_root":
            return "/root/.config/HyperHDR/lut_lin_tables.3d"
        if mode == "trixie_user":
            return "/root/.config/HyperHDR/lut_lin_tables.3d" if user == "root" else f"/home/{user}/.config/HyperHDR/lut_lin_tables.3d"
        if mode == "root":
            return "/root/.hyperhdr/lut_lin_tables.3d"
        if mode == "user":
            return "/root/.hyperhdr/lut_lin_tables.3d" if user == "root" else f"/home/{user}/.hyperhdr/lut_lin_tables.3d"
        custom = str(self.profile.get("pi_lut_path", "")).strip()
        return custom or "/root/.config/HyperHDR/lut_lin_tables.3d"

    def resolve_service_user(self) -> str:
        mode = str(self.profile.get("pi_service_mode", "trixie_root")).strip().lower()
        if mode in ("root", "trixie_root"):
            return "root"
        user = str(self.profile.get("pi_ssh_user", "pi")).strip() or "pi"
        if mode == "custom" and str(self.profile.get("pi_lut_path", "")).startswith("/root/"):
            return "root"
        return user

    def save_profile(self, updates: dict[str, Any]):
        for k in (
            "hyperhdr_name",
            "hyperhdr_host",
            "hyperhdr_rpc_port",
            "pi_ssh_port",
            "pi_ssh_user",
            "pi_service_mode",
            "pi_lut_path",
            "hdr_luminance_boost",
            "auto_push_swatch",
            "auto_sync_hyperhdr_hdr",
            "hdr_paper_white_nits",
            "active_table_key",
            "diodes",
            "palette",
        ):
            if k in updates and updates[k] is not None:
                if k == "hyperhdr_name":
                    val = str(updates[k]).strip()
                    if val:
                        self.profile[k] = val
                else:
                    self.profile[k] = updates[k]
        if "table_trims" in updates and isinstance(updates["table_trims"], dict):
            for tk, tv in DEFAULT_TABLE_TRIMS.items():
                if tk in updates["table_trims"] and isinstance(updates["table_trims"][tk], dict):
                    self.profile["table_trims"][tk] = {**self.profile["table_trims"].get(tk, tv), **updates["table_trims"][tk]}
        if "swatch_oklch" in updates and isinstance(updates["swatch_oklch"], dict):
            for hid, ov in updates["swatch_oklch"].items():
                if isinstance(ov, dict):
                    self.profile.setdefault("swatch_oklch", {})[hid] = {
                        "l": float(ov.get("l", 1.0)),
                        "c": float(ov.get("c", 1.0)),
                        "h": float(ov.get("h", 0.0)),
                    }
        if "pi_ssh_password" in updates and str(updates["pi_ssh_password"]) != "":
            self.profile["pi_ssh_password"] = str(updates["pi_ssh_password"])

        if self.profile.get("pi_service_mode") in ("trixie_root", "trixie_user", "root", "user"):
            self.profile["pi_lut_path"] = self.resolve_target_lut_path()
        self.status["detected_lut_path"] = self.resolve_target_lut_path()
        self.profile_path.write_text(json.dumps(self.profile, indent=2), encoding="utf-8")

    def export_calibration_data(self) -> dict[str, Any]:
        return {
            "schema": "vrroom_studio_nonlinear_calibration_v2",
            "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "hyperhdr_name": self.profile.get("hyperhdr_name", "Pi 3B"),
            "hdr_luminance_boost": self.profile.get("hdr_luminance_boost", 1.00),
            "active_table_key": self.profile.get("active_table_key", "block_2_yuv_sdr"),
            "table_trims": self.profile.get("table_trims", {}),
            "swatch_oklch": self.profile.get("swatch_oklch", {}),
            "diodes": self.profile.get("diodes", []),
            "palette": self.profile.get("palette", {}),
        }

    def import_calibration_data(self, data: dict[str, Any]) -> dict[str, Any]:
        src = data.get("profile") if isinstance(data.get("profile"), dict) else data
        if not isinstance(src, dict) or not any(k in src for k in ("diodes", "palette", "table_trims", "swatch_oklch")):
            return {"ok": False, "detail": "Invalid calibration JSON — missing diodes, palette, or table_trims."}
        updates: dict[str, Any] = {}
        for k in ("hdr_luminance_boost", "active_table_key", "table_trims", "swatch_oklch", "diodes", "palette"):
            if k in src:
                updates[k] = src[k]
        self.save_profile(updates)
        self.status["last_msg"] = "Imported Nonlinear Color Calibration Profile (.json) — all curves, 30° swatches & OKLCH trims restored!"
        return {"ok": True, "detail": self.status["last_msg"]}

    def get_public_state(self) -> dict[str, Any]:
        safe_prof = {k: v for k, v in self.profile.items() if k not in ("pi_ssh_password", "_last_addon_hyperhdr")}
        safe_prof["password_set"] = bool(self.profile.get("pi_ssh_password"))
        safe_prof["resolved_lut_path"] = self.resolve_target_lut_path()
        safe_prof["resolved_service_unit"] = f"hyperhdr@{self.resolve_service_user()}"
        self.status["has_base_lut"] = self.base_lut_cache.exists()
        self.status["detected_lut_path"] = safe_prof["resolved_lut_path"]
        return {
            "profile": safe_prof,
            "status": self.status,
            "training_hues": TRAINING_HUES,
        }

    def _effective_swatch_channel_vec(self, hue_id: str) -> np.ndarray:
        diodes = self.profile.get("diodes", DEFAULT_DIODES)
        num_ch = len(diodes)
        raw_mags = self.profile.get("palette", {}).get(hue_id, [1.0, 0.79, 0.76, 0.0, 0.0, 0.0])
        vec = np.zeros(num_ch, dtype=np.float32)
        for i in range(min(num_ch, len(raw_mags))):
            vec[i] = float(np.clip(raw_mags[i], 0.0, 1.0))

        ok_cfg = self.profile.get("swatch_oklch", {}).get(hue_id, {"l": 1.0, "c": 1.0, "h": 0.0})
        l_sc = float(ok_cfg.get("l", 1.0))
        c_sc = float(ok_cfg.get("c", 1.0))
        h_sh = float(ok_cfg.get("h", 0.0))

        if num_ch >= 3 and (abs(l_sc - 1.0) >= 1e-4 or abs(c_sc - 1.0) >= 1e-4 or abs(h_sh) >= 1e-3):
            rgb3 = vec[:3].reshape(1, 3)
            adj3 = apply_oklch_trim_srgb01(rgb3, lightness_scale=l_sc, chroma_scale=c_sc, hue_deg=h_sh)[0]
            vec[:3] = adj3
            if num_ch > 3:
                vec[3:] = np.clip(vec[3:] * l_sc, 0.0, 1.0)
        return vec

    def eval_diode_mix_to_hw_rgb(self, channel_levels_0_1: list[float] | np.ndarray, table_key: str | None = None) -> tuple[int, int, int]:
        lvls = np.array(channel_levels_0_1, dtype=np.float32).copy()
        if table_key and len(lvls) >= 3:
            t_cfg = self.profile.get("table_trims", {}).get(table_key, {})
            if t_cfg:
                lvls[:3] = apply_oklch_trim_srgb01(
                    lvls[:3].reshape(1, 3),
                    lightness_scale=float(t_cfg.get("lightness", 1.0)),
                    chroma_scale=float(t_cfg.get("chroma", 1.0)),
                    hue_deg=float(t_cfg.get("hue_deg", 0.0)),
                    gamma=float(t_cfg.get("gamma", 1.0)),
                )[0]

        r_acc, g_acc, b_acc = 0.0, 0.0, 0.0
        diodes = self.profile.get("diodes", DEFAULT_DIODES)
        for idx, diode in enumerate(diodes):
            if not diode.get("enabled", False) or idx >= len(lvls):
                continue
            lvl = float(np.clip(lvls[idx], 0.0, 1.0))
            lut_256 = evaluate_pchip_256(diode.get("curve_points", [0, 22, 58, 128, 255]))
            pwm_val = float(lut_256[int(round(lvl * 255.0))])
            weights = diode.get("hw_rgb_weights", [1.0, 0.0, 0.0])
            r_acc += pwm_val * float(weights[0])
            g_acc += pwm_val * float(weights[1])
            b_acc += pwm_val * float(weights[2])
        return (
            int(np.clip(round(r_acc), 0, 255)),
            int(np.clip(round(g_acc), 0, 255)),
            int(np.clip(round(b_acc), 0, 255)),
        )

    async def _rpc_post(self, payload: dict[str, Any], timeout: float = 4.0) -> dict[str, Any]:
        host = str(self.profile.get("hyperhdr_host", "192.168.1.145")).strip()
        port = int(self.profile.get("hyperhdr_rpc_port", 8090))
        url = f"http://{host}:{port}/json-rpc"
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, timeout=timeout) as resp:
                return await resp.json(content_type=None)

    async def test_hyperhdr_rpc(self) -> dict[str, Any]:
        try:
            data = await self._rpc_post({"command": "serverinfo"})
            info = data.get("info", {})
            leds = info.get("leds", [])
            for comp in info.get("components", []):
                if isinstance(comp, dict) and comp.get("name") == "HDRTONEMAPPING":
                    self.status["hdr_tone_mapping"] = bool(comp.get("enabled", False))
            self.status["rpc_connected"] = bool(data.get("success", True))
            self.status["led_count"] = len(leds)
            host = self.profile.get("hyperhdr_host")
            dev_name = self.profile.get("hyperhdr_name", "Pi 3B")
            self.status["last_msg"] = (
                f"Connected to HyperHDR ({dev_name}) @ {host}:{self.profile.get('hyperhdr_rpc_port')} "
                f"({len(leds)} LEDs online | Target: {self.resolve_target_lut_path()})."
            )
            return {"ok": True, "led_count": len(leds), "detail": self.status["last_msg"]}
        except Exception as exc:
            self.status["rpc_connected"] = False
            self.status["last_msg"] = f"HyperHDR JSON-RPC connection failed ({self.profile.get('hyperhdr_host')}): {exc}"
            return {"ok": False, "detail": self.status["last_msg"]}

    async def set_hyperhdr_hdr_mode(self, enabled: bool, reason: str = "Manual") -> dict[str, Any]:
        try:
            res = await self._rpc_post({
                "command": "componentstate",
                "componentstate": {"component": "HDRTONEMAPPING", "state": bool(enabled)},
            })
            ok = bool(res.get("success", True))
            if ok:
                self.status["hdr_tone_mapping"] = bool(enabled)
                self.status["rpc_connected"] = True
            tbl_desc = "HDR LUT Table 1 (YUV) / Table 0 (MJPEG)" if enabled else "SDR LUT Table 2 (YUV SDR)"
            self.status["last_msg"] = f"HyperHDR HDRTONEMAPPING -> {'ON' if enabled else 'OFF'} ({reason}) — Grabber now reads {tbl_desc}."
            return {"ok": ok, "hdr_tone_mapping": self.status["hdr_tone_mapping"], "detail": self.status["last_msg"]}
        except Exception as exc:
            self.status["last_msg"] = f"Failed to toggle HyperHDR HDRTONEMAPPING: {exc}"
            return {"ok": False, "detail": self.status["last_msg"]}

    @staticmethod
    def _write_rgb_png_file(target: Path, img: np.ndarray):
        raw_b64 = encode_rgb_png_base64(img)
        target.write_bytes(base64.b64decode(raw_b64))

    def _mirror_to_share(self, src_file: Path):
        try:
            if self.share_patterns_dir.exists():
                dst = self.share_patterns_dir / src_file.name
                if not dst.exists() or dst.stat().st_size != src_file.stat().st_size:
                    dst.write_bytes(src_file.read_bytes())
        except Exception:
            pass

    def ensure_builtin_test_patterns(self):
        # 1. 360-degree Hue Spectrum + Saturation/Value Gradient + Full Grayscale Ramp (960x540)
        p1 = self.patterns_dir / "builtin_spectrum_gradient.png"
        if not p1.exists():
            w, h = 960, 540
            x = np.linspace(0.0, 6.0, w, endpoint=False, dtype=np.float32)[None, :]
            top_h = int(h * 0.72)
            yt = np.linspace(0.0, 1.0, top_h, dtype=np.float32)[:, None]
            sat = np.clip(yt * 1.6, 0.08, 1.0)
            val = np.clip((1.15 - yt * 0.85), 0.12, 1.0)
            c = val * sat
            xv = c * (1.0 - np.abs((x % 2.0) - 1.0))
            m = val - c
            r = np.zeros((top_h, w), dtype=np.float32)
            g = np.zeros((top_h, w), dtype=np.float32)
            b = np.zeros((top_h, w), dtype=np.float32)
            s0 = (x < 1.0); r = np.where(s0, c, r); g = np.where(s0, xv, g)
            s1 = (x >= 1.0) & (x < 2.0); r = np.where(s1, xv, r); g = np.where(s1, c, g)
            s2 = (x >= 2.0) & (x < 3.0); g = np.where(s2, c, g); b = np.where(s2, xv, b)
            s3 = (x >= 3.0) & (x < 4.0); g = np.where(s3, xv, g); b = np.where(s3, c, b)
            s4 = (x >= 4.0) & (x < 5.0); r = np.where(s4, xv, r); b = np.where(s4, c, b)
            s5 = (x >= 5.0); r = np.where(s5, c, r); b = np.where(s5, xv, b)
            top_rgb = np.clip(np.rint(np.stack([r + m, g + m, b + m], axis=-1) * 255.0), 0, 255).astype(np.uint8)
            bot_h = h - top_h
            gray = np.clip(np.rint(np.linspace(0.0, 255.0, w, dtype=np.float32)), 0, 255).astype(np.uint8)
            bot_rgb = np.broadcast_to(gray[None, :, None], (bot_h, w, 3)).copy()
            bot_rgb[:4, :, :] = 0
            img1 = np.concatenate([top_rgb, bot_rgb], axis=0)
            self._write_rgb_png_file(p1, img1)
        self._mirror_to_share(p1)

        # 2. RGBW Continuous Ramps + 5-Bar Step Reference (960x540)
        p2 = self.patterns_dir / "builtin_rgbw_5bar_ramps.png"
        if not p2.exists():
            w, h = 960, 540
            img2 = np.zeros((h, w, 3), dtype=np.uint8)
            ramp = np.clip(np.rint(np.linspace(0.0, 255.0, w, dtype=np.float32)), 0, 255).astype(np.uint8)
            bands = [
                (0, 110, (1, 0, 0)),
                (114, 224, (0, 1, 0)),
                (228, 338, (0, 0, 1)),
                (342, 452, (1, 1, 1)),
            ]
            for y0, y1, (wr, wg, wb) in bands:
                if wr: img2[y0:y1, :, 0] = ramp[None, :]
                if wg: img2[y0:y1, :, 1] = ramp[None, :]
                if wb: img2[y0:y1, :, 2] = ramp[None, :]
            steps = [255, 192, 128, 64, 0]
            cw = w // 5
            for idx, sv in enumerate(steps):
                img2[460:, idx * cw:(idx + 1) * cw - 3, :] = sv
            self._write_rgb_png_file(p2, img2)
        self._mirror_to_share(p2)

        # 3. 12-Hue 30-Degree Perimeter Border + Cinema Skin-Tone / Shadow Chart (960x540)
        p3 = self.patterns_dir / "builtin_12hue_cinema_chart.png"
        if not p3.exists():
            w, h = 960, 540
            img3 = np.full((h, w, 3), 24, dtype=np.uint8)
            hues_rgb = [
                [255, 0, 0], [255, 128, 0], [255, 255, 0], [128, 255, 0],
                [0, 255, 0], [0, 255, 128], [0, 255, 255], [0, 128, 255],
                [0, 0, 255], [128, 0, 255], [255, 0, 255], [255, 0, 128],
            ]
            bw_top = w // 6
            bh_border = 88
            for i in range(6):
                img3[:bh_border, i * bw_top:(i + 1) * bw_top, :] = hues_rgb[i]
                img3[h - bh_border:, i * bw_top:(i + 1) * bw_top, :] = hues_rgb[11 - i]
            img3[bh_border:h - bh_border, :80, :] = [255, 0, 128]
            img3[bh_border:h - bh_border, w - 80:, :] = [0, 255, 128]
            patches = [
                [194, 150, 130], [115, 82, 68], [224, 148, 68],
                [28, 78, 108], [88, 122, 62], [255, 255, 255],
                [160, 160, 160], [80, 80, 80], [28, 28, 28],
            ]
            pw = (w - 180) // len(patches)
            for idx, rgb in enumerate(patches):
                x0 = 90 + idx * pw
                img3[150:390, x0:x0 + pw - 8, :] = rgb
            self._write_rgb_png_file(p3, img3)
        self._mirror_to_share(p3)

    @staticmethod
    def _sanitize_pattern_name(filename: str) -> str:
        base = os.path.basename(filename or "pattern.png")
        clean = re.sub(r"[^a-zA-Z0-9._-]+", "_", base).strip("._")
        return clean or "custom_pattern.png"

    def list_test_patterns(self) -> list[dict[str, Any]]:
        self.ensure_builtin_test_patterns()
        allowed_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".mp4", ".webm", ".mkv"}
        items: list[dict[str, Any]] = []
        hdr_dir = self.patterns_dir / "hdr10"
        labels = {
            "builtin_spectrum_gradient.png": "Built-in: 360° Hue Spectrum + Grayscale Gradient",
            "builtin_rgbw_5bar_ramps.png": "Built-in: RGBW Continuous Ramps + 5-Bar Steps",
            "builtin_12hue_cinema_chart.png": "Built-in: 12-Hue Perimeter + Cinema Skin/Shadow",
        }
        for p in sorted(self.patterns_dir.iterdir(), key=lambda x: (not x.name.startswith("builtin_"), x.name.lower())):
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext not in allowed_exts:
                continue
            hdr_mp4 = hdr_dir / f"{p.stem}_hdr10.mp4"
            items.append({
                "name": p.name,
                "label": labels.get(p.name, f"Custom: {p.name}"),
                "stem": p.stem,
                "is_builtin": p.name.startswith("builtin_"),
                "is_video": ext in {".mp4", ".webm", ".mkv"},
                "bytes": p.stat().st_size,
                "has_hdr10_mp4": hdr_mp4.exists(),
                "hdr10_mp4_name": hdr_mp4.name if hdr_mp4.exists() else None,
                "url": f"./api/tuner/patterns/file/{p.name}",
                "hdr10_url": f"./api/tuner/patterns/hdr10/{hdr_mp4.name}" if hdr_mp4.exists() else None,
            })
        return items

    async def save_uploaded_pattern(self, upload_file: Any) -> dict[str, Any]:
        clean_name = self._sanitize_pattern_name(getattr(upload_file, "filename", "custom_pattern.png"))
        if clean_name.startswith("builtin_"):
            clean_name = "custom_" + clean_name
        ext = Path(clean_name).suffix.lower()
        allowed_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".avif", ".mp4", ".webm", ".mkv"}
        if ext not in allowed_exts:
            return {"ok": False, "detail": f"Unsupported file type '{ext}'. Upload PNG, JPG, WEBP, GIF, BMP, AVIF, MP4, or WEBM."}
        target = self.patterns_dir / clean_name
        total = 0
        with target.open("wb") as dst:
            while True:
                chunk = await upload_file.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)
                total += len(chunk)
        self._mirror_to_share(target)
        self.status["last_msg"] = f"Uploaded custom test pattern '{clean_name}' ({total:,} bytes) — saved to /backup & /share/vrroom_test_patterns!"
        return {"ok": True, "name": clean_name, "bytes": total, "patterns": self.list_test_patterns(), "detail": self.status["last_msg"]}

    def delete_test_pattern(self, name: str) -> dict[str, Any]:
        clean = self._sanitize_pattern_name(name)
        if clean.startswith("builtin_"):
            return {"ok": False, "detail": "Built-in reference patterns cannot be deleted."}
        target = self.patterns_dir / clean
        hdr_mp4 = self.patterns_dir / "hdr10" / f"{target.stem}_hdr10.mp4"
        target.unlink(missing_ok=True)
        hdr_mp4.unlink(missing_ok=True)
        try:
            (self.share_patterns_dir / clean).unlink(missing_ok=True)
            (self.share_patterns_dir / hdr_mp4.name).unlink(missing_ok=True)
        except Exception:
            pass
        self.status["last_msg"] = f"Deleted custom test pattern '{clean}'."
        return {"ok": True, "patterns": self.list_test_patterns(), "detail": self.status["last_msg"]}

    def _encode_hdr10_mp4_sync(self, name: str, paper_white_nits: int = 203) -> dict[str, Any]:
        clean = self._sanitize_pattern_name(name)
        src = self.patterns_dir / clean
        if not src.exists():
            return {"ok": False, "detail": f"Pattern '{clean}' not found."}
        hdr_dir = self.patterns_dir / "hdr10"
        hdr_dir.mkdir(parents=True, exist_ok=True)
        out_mp4 = hdr_dir / f"{src.stem}_hdr10.mp4"

        nits = max(80, min(600, int(paper_white_nits)))
        is_vid = src.suffix.lower() in {".mp4", ".webm", ".mkv"}

        x265_params = (
            "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:"
            "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):"
            f"max-cll={nits},{int(nits*0.85)}:hdr10=1:repeat-headers=1"
        )

        if not is_vid:
            dec = subprocess.run(
                [
                    "ffmpeg", "-v", "error", "-i", str(src),
                    "-vf", "scale=1920:1080:flags=lanczos",
                    "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
                ],
                capture_output=True,
            )
            if dec.returncode != 0 or len(dec.stdout) != 1920 * 1080 * 3:
                return {"ok": False, "detail": f"ffmpeg decode failed: {dec.stderr.decode('utf-8', 'replace')[:240]}"}

            srgb = np.frombuffer(dec.stdout, dtype=np.uint8).reshape(1080, 1920, 3).astype(np.float32) / 255.0
            # Exact IEC 61966-2-1 sRGB -> Linear Rec.709 -> Linear ITU-R BT.2020 -> SMPTE ST.2084 (PQ) 16-bit
            lin709 = np.where(srgb <= 0.04045, srgb / 12.92, ((srgb + 0.055) / 1.055) ** 2.4)
            m_709_to_2020 = np.array([
                [0.6274040, 0.3292820, 0.0433136],
                [0.0690970, 0.9195400, 0.0113612],
                [0.0163916, 0.0880132, 0.8955950],
            ], dtype=np.float32)
            lin2020 = np.clip(lin709 @ m_709_to_2020.T, 0.0, 1.0)
            L = np.clip(lin2020 * (float(nits) / 10000.0), 0.0, 1.0)
            m1 = 2610.0 / 16384.0
            m2 = (2523.0 / 4096.0) * 128.0
            c1 = 3424.0 / 4096.0
            c2 = (2413.0 / 4096.0) * 32.0
            c3 = (2392.0 / 4096.0) * 32.0
            Lm1 = np.power(L, m1)
            pq = np.power((c1 + c2 * Lm1) / (1.0 + c3 * Lm1), m2)
            rgb48 = np.clip(np.rint(pq * 65535.0), 0, 65535).astype("<u2").tobytes()

            with tempfile.NamedTemporaryFile(suffix=".rgb48", delete=False) as tf:
                tf.write(rgb48)
                raw_tmp = tf.name
            try:
                enc_cmd = [
                    "ffmpeg", "-y", "-v", "error",
                    "-loop", "1", "-f", "rawvideo", "-pix_fmt", "rgb48le", "-s", "1920x1080", "-framerate", "2",
                    "-t", "30", "-i", raw_tmp,
                    "-vf", "scale=1920:1080:out_color_matrix=bt2020:out_range=tv,format=yuv420p10le",
                    "-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-preset", "ultrafast", "-crf", "12",
                    "-tag:v", "hvc1",
                    "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
                    "-x265-params", x265_params,
                    "-movflags", "+faststart",
                    str(out_mp4),
                ]
                enc = subprocess.run(enc_cmd, capture_output=True)
            finally:
                try:
                    os.unlink(raw_tmp)
                except OSError:
                    pass
        else:
            enc = subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error", "-i", str(src),
                    "-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-preset", "ultrafast", "-crf", "14",
                    "-tag:v", "hvc1",
                    "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
                    "-x265-params", x265_params,
                    "-movflags", "+faststart",
                    str(out_mp4),
                ],
                capture_output=True,
            )

        if enc.returncode != 0 or not out_mp4.exists():
            return {"ok": False, "detail": f"HDR10 HEVC encode failed: {enc.stderr.decode('utf-8', 'replace')[:300]}"}

        self._mirror_to_share(out_mp4)
        self.status["last_msg"] = (
            f"Built True 10-bit BT.2020 PQ HDR10 video '{out_mp4.name}' ({nits} nits reference white)! "
            "Mirrored to /share/vrroom_test_patterns & ready for Shield VLC/Kodi, Cast File, or PC HDMI!"
        )
        return {
            "ok": True,
            "hdr10_mp4_name": out_mp4.name,
            "hdr10_url": f"./api/tuner/patterns/hdr10/{out_mp4.name}",
            "share_path": f"/share/vrroom_test_patterns/{out_mp4.name}",
            "patterns": self.list_test_patterns(),
            "detail": self.status["last_msg"],
        }

    async def encode_hdr10_mp4(self, name: str, paper_white_nits: int = 203) -> dict[str, Any]:
        return await asyncio.to_thread(self._encode_hdr10_mp4_sync, name, paper_white_nits)

    def _transform_pattern_via_live_cube_sync(self, name: str, apply_table_trim: bool = True) -> tuple[bool, str]:
        clean = self._sanitize_pattern_name(name)
        src = self.patterns_dir / clean
        if not src.exists():
            return False, f"Pattern '{clean}' not found."
        dec = subprocess.run(
            [
                "ffmpeg", "-v", "error", "-i", str(src),
                "-vf", "scale=320:180:flags=bilinear",
                "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
            ],
            capture_output=True,
        )
        if dec.returncode != 0 or len(dec.stdout) != 320 * 180 * 3:
            return False, f"Could not decode '{clean}' for LED preview: {dec.stderr.decode('utf-8', 'replace')[:180]}"

        frame = np.frombuffer(dec.stdout, dtype=np.uint8).reshape(180, 320, 3)
        cube_b0, cube_b1, cube_b2 = self._build_three_table_transfer_cubes()
        t_key = str(self.profile.get("active_table_key", "block_2_yuv_sdr")) if apply_table_trim else ""
        if t_key == "block_0_rgb_hdr":
            cube = cube_b0
        elif t_key == "block_1_yuv_hdr":
            cube = cube_b1
        else:
            cube = cube_b2
        mapped = cube[frame[..., 0], frame[..., 1], frame[..., 2]]
        return True, encode_rgb_png_base64(mapped)

    async def preview_custom_pattern_on_leds(self, name: str, apply_table_trim: bool = True) -> dict[str, Any]:
        ok_dec, b64_or_err = await asyncio.to_thread(self._transform_pattern_via_live_cube_sync, name, apply_table_trim)
        if not ok_dec:
            self.status["last_msg"] = b64_or_err
            return {"ok": False, "detail": b64_or_err}
        res = await self._rpc_post({
            "command": "image",
            "imagedata": b64_or_err,
            "format": "auto",
            "name": "CustomPatternSim",
            "priority": 50,
        })
        ok = bool(res.get("success", False))
        if not ok:
            self.status["last_msg"] = f"HyperHDR rejected pattern preview: {res}"
            return {"ok": False, "detail": self.status["last_msg"]}
        self.status["rpc_connected"] = True
        self.status["test_frame_active"] = "pattern"
        t_key = str(self.profile.get("active_table_key", "block_2_yuv_sdr"))
        self.status["last_msg"] = f"LIVE PATTERN SIM ACTIVE ('{name}' via {t_key}) — Click 'Stop Test Frames' to return to Live HDMI."
        return {"ok": True, "active_mode": "pattern", "detail": self.status["last_msg"]}

    async def bounce_usb_grabber(self) -> dict[str, Any]:
        try:
            await self._rpc_post({"command": "componentstate", "componentstate": {"component": "VIDEOGRABBER", "state": False}})
            await asyncio.sleep(1.4)
            res = await self._rpc_post({"command": "componentstate", "componentstate": {"component": "VIDEOGRABBER", "state": True}})
            ok = bool(res.get("success", True))
            self.status["last_msg"] = "Reset HyperHDR V4L2 USB Grabber (toggled VIDEOGRABBER OFF -> ON to resync YUYV byte alignment)."
            return {"ok": ok, "detail": self.status["last_msg"]}
        except Exception as exc:
            self.status["last_msg"] = f"USB Grabber reset failed: {exc}"
            return {"ok": False, "detail": self.status["last_msg"]}

    async def preview_5bar_diode(self, diode_index: int, curve_points: list[float] | None = None) -> dict[str, Any]:
        diodes = self.profile.get("diodes", DEFAULT_DIODES)
        if not (0 <= diode_index < len(diodes)):
            raise ValueError("Invalid diode index")
        diode = diodes[diode_index]
        if curve_points is not None and len(curve_points) == 5:
            diode["curve_points"] = [float(x) for x in curve_points]

        lut_256 = evaluate_pchip_256(diode["curve_points"])
        weights = diode.get("hw_rgb_weights", [1.0, 0.0, 0.0])

        step_indices = [255, 192, 128, 64, 0]
        bar_colors = []
        for s_idx in step_indices:
            pwm = float(lut_256[s_idx])
            bar_colors.append([
                int(np.clip(round(pwm * float(weights[0])), 0, 255)),
                int(np.clip(round(pwm * float(weights[1])), 0, 255)),
                int(np.clip(round(pwm * float(weights[2])), 0, 255)),
            ])

        width, height = 320, 180
        img = np.zeros((height, width, 3), dtype=np.uint8)
        col_w = width // 5
        for b_idx, rgb in enumerate(bar_colors):
            x0 = b_idx * col_w
            x1 = x0 + col_w - (6 if b_idx < 4 else 0)
            img[:, x0:x1, :] = np.array(rgb, dtype=np.uint8)

        b64_png = encode_rgb_png_base64(img)
        res = await self._rpc_post({
            "command": "image",
            "imagedata": b64_png,
            "format": "auto",
            "name": "Trainer5Bar",
            "priority": 50,
        })
        ok = bool(res.get("success", False))
        if not ok:
            err = res.get("error", str(res))
            self.status["last_msg"] = f"HyperHDR rejected 5-Bar image: {err}"
            return {"ok": False, "detail": self.status["last_msg"]}

        self.status["rpc_connected"] = True
        self.status["test_frame_active"] = "5bar"
        self.status["last_msg"] = f"LIVE 5-BAR ACTIVE ({diode['name']}): PWM Bars {bar_colors} — Click 'Stop Test Frames' to exit."
        return {
            "ok": True,
            "active_mode": "5bar",
            "detail": self.status["last_msg"],
            "bar_rgb_outputs": bar_colors,
            "curve_256": lut_256.tolist(),
        }

    async def preview_hue_swatch(
        self,
        hue_id: str,
        channel_mags: list[float] | None = None,
        preview_table_trim: bool = False,
    ) -> dict[str, Any]:
        if channel_mags is not None:
            self.profile.setdefault("palette", {})[hue_id] = [float(x) for x in channel_mags]
        eff_vec = self._effective_swatch_channel_vec(hue_id)
        t_key = str(self.profile.get("active_table_key", "block_2_yuv_sdr")) if preview_table_trim else None
        r, g, b = self.eval_diode_mix_to_hw_rgb(eff_vec, table_key=t_key)

        res = await self._rpc_post({
            "command": "color",
            "color": [r, g, b],
            "priority": 50,
        })
        ok = bool(res.get("success", False))
        if not ok:
            err = res.get("error", str(res))
            self.status["last_msg"] = f"HyperHDR rejected swatch command: {err}"
            return {"ok": False, "detail": self.status["last_msg"]}

        self.status["rpc_connected"] = True
        self.status["test_frame_active"] = "swatch"
        trim_note = f" + {t_key}" if t_key else ""
        self.status["last_msg"] = f"LIVE SWATCH ACTIVE ('{hue_id}'{trim_note} -> RGB {r}, {g}, {b}) — Click 'Stop Test Frames' to exit."
        return {"ok": True, "active_mode": "swatch", "hw_rgb": [r, g, b], "detail": self.status["last_msg"]}

    async def clear_live_override(self) -> dict[str, Any]:
        r50 = await self._rpc_post({"command": "clear", "priority": 50})
        r10 = await self._rpc_post({"command": "clear", "priority": 10})
        r_all = await self._rpc_post({"command": "clear", "priority": -1})
        try:
            await self._rpc_post({"command": "componentstate", "componentstate": {"component": "VIDEOGRABBER", "state": True}})
        except Exception:
            pass
        self.status["test_frame_active"] = False
        self.status["last_msg"] = "Test frames OFF — Cleared HyperHDR overrides; LEDs returned to live HDMI video."
        ok = bool(r50.get("success", False) or r10.get("success", False) or r_all.get("success", False))
        return {"ok": ok, "active_mode": False, "detail": self.status["last_msg"]}

    def _build_three_table_transfer_cubes(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        diodes = self.profile.get("diodes", DEFAULT_DIODES)
        hdr_boost = float(self.profile.get("hdr_luminance_boost", 1.00))
        trims = self.profile.get("table_trims", DEFAULT_TABLE_TRIMS)

        active_diodes = []
        for idx, d in enumerate(diodes):
            if d.get("enabled", False):
                active_diodes.append((
                    idx,
                    evaluate_pchip_256(d.get("curve_points", [0, 22, 58, 128, 255])),
                    np.array(d.get("hw_rgb_weights", [1.0, 0.0, 0.0]), dtype=np.float32),
                ))

        num_ch = len(diodes)
        hue_matrix = np.zeros((12, num_ch), dtype=np.float32)
        for h_idx in range(12):
            hid = f"hue_{h_idx * 30}"
            hue_matrix[h_idx] = self._effective_swatch_channel_vec(hid)

        white_vec = self._effective_swatch_channel_vec("white")

        wall_cube = np.zeros((256, 256, 256, 3), dtype=np.uint8)
        g_grid, b_grid = np.meshgrid(
            np.arange(256, dtype=np.float32),
            np.arange(256, dtype=np.float32),
            indexing="ij",
        )

        for r_val in range(256):
            r = np.full_like(g_grid, float(r_val))
            mx = np.maximum(r, np.maximum(g_grid, b_grid))
            mn = np.minimum(r, np.minimum(g_grid, b_grid))
            diff = mx - mn

            val = mx / 255.0
            sat = np.divide(diff, mx, out=np.zeros_like(mx), where=mx > 0)

            hue = np.zeros_like(mx)
            mask = diff > 0
            rm = mask & (mx == r)
            gm = mask & (mx == g_grid) & ~rm
            bm = mask & ~rm & ~gm
            hue[rm] = ((g_grid[rm] - b_grid[rm]) / diff[rm]) % 6.0
            hue[gm] = ((b_grid[gm] - r[gm]) / diff[gm]) + 2.0
            hue[bm] = ((r[bm] - g_grid[bm]) / diff[bm]) + 4.0

            hue12 = hue * 2.0
            fl = np.floor(hue12)
            idx0 = fl.astype(np.int32) % 12
            idx1 = (idx0 + 1) % 12
            frac = (hue12 - fl)[..., None]

            pure_ch = hue_matrix[idx0] * (1.0 - frac) + hue_matrix[idx1] * frac
            base_mix = white_vec * (1.0 - sat[..., None]) + pure_ch * sat[..., None]

            ch_levels = base_mix * val[..., None]
            ch_idx_255 = np.clip(np.rint(ch_levels * 255.0), 0, 255).astype(np.int32)
            hw_rgb = np.zeros((256, 256, 3), dtype=np.float32)
            for d_idx, lut_256, weights in active_diodes:
                pwm_plane = lut_256[ch_idx_255[..., d_idx]].astype(np.float32)
                hw_rgb += pwm_plane[..., None] * weights
            wall_cube[r_val] = np.clip(np.rint(hw_rgb), 0, 255).astype(np.uint8)

        def compose_table_cube(t_key: str, apply_hdr_boost: bool) -> np.ndarray:
            t_cfg = trims.get(t_key, {})
            l_sc = float(t_cfg.get("lightness", 1.0))
            c_sc = float(t_cfg.get("chroma", 1.0))
            h_sh = float(t_cfg.get("hue_deg", 0.0))
            gam = float(t_cfg.get("gamma", 1.0))
            eff_gam = gam * (hdr_boost if apply_hdr_boost else 1.0)

            is_identity = (
                abs(l_sc - 1.0) < 1e-4
                and abs(c_sc - 1.0) < 1e-4
                and abs(h_sh) < 1e-3
                and abs(eff_gam - 1.0) < 1e-4
            )
            if is_identity:
                return wall_cube

            out_cube = np.zeros((256, 256, 256, 3), dtype=np.uint8)
            gb_01_g = g_grid / 255.0
            gb_01_b = b_grid / 255.0
            for r_val in range(256):
                plane = np.stack([np.full_like(gb_01_g, r_val / 255.0), gb_01_g, gb_01_b], axis=-1)
                trimmed = apply_oklch_trim_srgb01(
                    plane,
                    lightness_scale=l_sc,
                    chroma_scale=c_sc,
                    hue_deg=h_sh,
                    gamma=eff_gam,
                )
                idx = np.clip(np.rint(trimmed * 255.0), 0, 255).astype(np.int32)
                out_cube[r_val] = wall_cube[idx[..., 0], idx[..., 1], idx[..., 2]]
            return out_cube

        cube_b0 = compose_table_cube("block_0_rgb_hdr", apply_hdr_boost=True)
        cube_b1 = compose_table_cube("block_1_yuv_hdr", apply_hdr_boost=True)
        cube_b2 = compose_table_cube("block_2_yuv_sdr", apply_hdr_boost=False)
        return cube_b0, cube_b1, cube_b2

    def _compile_full_3d_lut_sync(self) -> dict[str, Any]:
        t0 = time.monotonic()
        cube_b0, cube_b1, cube_b2 = self._build_three_table_transfer_cubes()
        cubes = (cube_b0, cube_b1, cube_b2)

        used_pi_base = False
        if self.base_lut_cache.exists() and self.base_lut_cache.stat().st_size == LUT_FULL_FILE_BYTES:
            used_pi_base = True
            with self.base_lut_cache.open("rb") as src, self.compiled_lut_path.open("wb") as dst:
                for blk_idx in range(3):
                    raw_block = np.frombuffer(src.read(LUT_SINGLE_BLOCK_BYTES), dtype=np.uint8).reshape(-1, 3)
                    c = cubes[blk_idx]
                    transformed = c[raw_block[:, 0], raw_block[:, 1], raw_block[:, 2]]
                    dst.write(transformed.tobytes())
        else:
            b0, b1, b2 = build_standalone_3block_base(hdr_boost=1.00)
            with self.compiled_lut_path.open("wb") as dst:
                for blk_idx, blk in enumerate((b0, b1, b2)):
                    c = cubes[blk_idx]
                    transformed = c[blk[:, 0], blk[:, 1], blk[:, 2]]
                    dst.write(transformed.tobytes())

        elapsed = round(time.monotonic() - t0, 2)
        return {
            "ok": True,
            "bytes": self.compiled_lut_path.stat().st_size,
            "elapsed_sec": elapsed,
            "chained_onto_pi_base_lut": used_pi_base,
            "file": str(self.compiled_lut_path),
        }

    async def compile_lut(self) -> dict[str, Any]:
        async with self._lock:
            self.status["compiling"] = True
            try:
                res = await asyncio.to_thread(self._compile_full_3d_lut_sync)
                mode_note = "chained onto PC/Pi base LUT" if res["chained_onto_pi_base_lut"] else "standalone 3-table LUT"
                self.status["last_msg"] = (
                    f"Compiled 144 MB 3-Table OKLCH lut_lin_tables.3d in {res['elapsed_sec']}s ({mode_note}). "
                    "Ready to deploy or download!"
                )
                return {**res, "detail": self.status["last_msg"]}
            finally:
                self.status["compiling"] = False

    def get_or_create_ssh_pubkey(self) -> dict[str, Any]:
        key_file = self.storage_dir / "id_ed25519"
        pub_file = self.storage_dir / "id_ed25519.pub"
        if not key_file.exists() or not pub_file.exists():
            key_file.unlink(missing_ok=True)
            pub_file.unlink(missing_ok=True)
            res = subprocess.run(
                ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "vrroom-studio@homeassistant", "-f", str(key_file)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0 or not pub_file.exists():
                return {"ok": False, "detail": f"ssh-keygen failed: {res.stderr or res.stdout}"}
            os.chmod(key_file, 0o600)
        pubkey = pub_file.read_text(encoding="utf-8").strip()
        user = str(self.profile.get("pi_ssh_user", "root")).strip() or "root"
        home_dir = "/root" if user == "root" else f"/home/{user}"
        install_cmd = f"mkdir -p {home_dir}/.ssh && chmod 700 {home_dir}/.ssh && echo '{pubkey}' >> {home_dir}/.ssh/authorized_keys && chmod 600 {home_dir}/.ssh/authorized_keys"
        return {"ok": True, "pubkey": pubkey, "install_cmd": install_cmd}

    def _pi_ssh_opts(self) -> list[str]:
        opts = [
            "-4",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=4",
            "-o", "NumberOfPasswordPrompts=1",
            "-o", "IPQoS=throughput",
            "-o", "KexAlgorithms=sntrup761x25519-sha512@openssh.com,curve25519-sha256,curve25519-sha256@libssh.org,ecdh-sha2-nistp256,diffie-hellman-group-exchange-sha256,diffie-hellman-group14-sha256",
        ]
        key_file = self.storage_dir / "id_ed25519"
        if key_file.exists():
            opts.extend(["-i", str(key_file), "-o", "PreferredAuthentications=publickey,password,keyboard-interactive"])
        else:
            opts.extend(["-o", "PreferredAuthentications=password,keyboard-interactive", "-o", "PubkeyAuthentication=no"])
        return opts

    def _format_ssh_failure(self, user: str, host: str, rc: int, out: str) -> str:
        pw_len = len(str(self.profile.get("pi_ssh_password") or ""))
        msg = f"Pi SSH failed ({user}@{host}, rc={rc}, pw_len={pw_len}): {out or 'Connection/Auth error'}"
        low = (out or "").lower()
        if "kex_exchange_identification" in low or "connection reset" in low:
            msg += (
                " — TIP: The Pi TCP-reset port 22 before authentication (check if the active HA NIC can reach "
                f"{host}:22, or if OpenSSH PerSourcePenalties/MaxStartups or fail2ban on the Pi temporarily throttled this IP)."
            )
        elif pw_len == 0 and "permission denied" in low:
            msg += " — No SSH password is saved yet! Type your Pi SSH password into the 'SSH Password' box and click Test SSH."
        elif "permission denied" in low:
            msg += (
                f" — The Pi rejected the {pw_len}-character password for '{user}'. Re-type '{user}'s exact SSH password in the 'SSH Password' box (or if '{user}' uses key-only login, try user 'pi')."
            )
        return msg

    @staticmethod
    def _sudo_shell_helper(q_pw: str) -> str:
        return (
            f"sdo() {{ if sudo -n true 2>/dev/null; then sudo -n \"$@\"; "
            f"else printf '%s\\n' {q_pw} | sudo -S -p '' \"$@\"; fi; }}; "
        )

    async def test_pi_ssh(self) -> dict[str, Any]:
        host = str(self.profile.get("hyperhdr_host", "192.168.1.145")).strip()
        port = str(self.profile.get("pi_ssh_port", 22))
        user = str(self.profile.get("pi_ssh_user", "root")).strip() or "pi"
        pw = str(self.profile.get("pi_ssh_password", ""))
        target = self.resolve_target_lut_path()
        needs_sudo = (user != "root" and target.startswith("/root/"))
        q_target = shlex.quote(target)
        q_pw = shlex.quote(pw)

        if needs_sudo:
            probe = (
                self._sudo_shell_helper(q_pw)
                + f"if sdo test -f {q_target}; then SZ=$(sdo stat -c '%s' {q_target} 2>/dev/null || echo '?'); "
                + f"printf '\\nSSH_OK:FOUND:%s\\n' \"$SZ\"; else printf '\\nSSH_OK:MISSING\\n'; fi"
            )
        else:
            probe = (
                f"if [ -f {q_target} ]; then SZ=$(stat -c '%s' {q_target} 2>/dev/null || echo '?'); "
                f"printf '\\nSSH_OK:FOUND:%s\\n' \"$SZ\"; else printf '\\nSSH_OK:MISSING\\n'; fi"
            )

        rc, out = await asyncio.to_thread(
            _pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", probe], pw, 20.0
        )
        if rc != 0:
            self.status["last_msg"] = self._format_ssh_failure(user, host, rc, out)
            return {"ok": False, "detail": self.status["last_msg"]}

        for ln in out.splitlines():
            if "SSH_OK:FOUND:" in ln:
                sz = ln.split("SSH_OK:FOUND:", 1)[1].strip()
                sudo_tag = " via sudo" if needs_sudo else ""
                self.status["last_msg"] = (
                    f"SSH Connected to {user}@{host}{sudo_tag}! Found LUT at {target} ({sz} bytes). Ready to Pull or Deploy!"
                )
                return {"ok": True, "found": True, "bytes": sz, "detail": self.status["last_msg"]}
            if "SSH_OK:MISSING" in ln:
                self.status["last_msg"] = (
                    f"SSH Connected to {user}@{host}, but {target} does not exist on that Pi yet."
                )
                return {"ok": True, "found": False, "detail": self.status["last_msg"]}

        self.status["last_msg"] = f"SSH connected to {user}@{host}, unexpected probe output: {out[:200]}"
        return {"ok": False, "detail": self.status["last_msg"]}

    async def append_uploaded_base_lut_chunk(
        self, chunk_bytes: bytes, offset: int, total_size: int, filename: str = "lut_lin_tables.3d"
    ) -> dict[str, Any]:
        if total_size != LUT_FULL_FILE_BYTES:
            self.status["last_msg"] = (
                f"Invalid .3d LUT size ({total_size:,} bytes) — expected exact 3-table 144 MB ({LUT_FULL_FILE_BYTES:,} bytes)."
            )
            return {"ok": False, "detail": self.status["last_msg"]}

        tmp_chunk_file = self.storage_dir / "tmp_chunked_base_lut.3d"
        try:
            if offset == 0:
                with tmp_chunk_file.open("wb") as f:
                    f.write(chunk_bytes)
            else:
                if not tmp_chunk_file.exists():
                    return {"ok": False, "detail": "Upload session reset — please retry Upload PC .3d."}
                cur_sz = tmp_chunk_file.stat().st_size
                if cur_sz != offset:
                    return {"ok": False, "detail": f"Chunk offset mismatch (expected {cur_sz}, got {offset})."}
                with tmp_chunk_file.open("ab") as f:
                    f.write(chunk_bytes)

            new_sz = tmp_chunk_file.stat().st_size
            if new_sz < LUT_FULL_FILE_BYTES:
                return {"ok": True, "complete": False, "received_bytes": new_sz}

            if new_sz > LUT_FULL_FILE_BYTES:
                tmp_chunk_file.unlink(missing_ok=True)
                return {"ok": False, "detail": f"Uploaded bytes ({new_sz:,}) exceeded 144 MB."}

            tmp_chunk_file.replace(self.base_lut_cache)
            self.status["has_base_lut"] = True
            self.status["last_msg"] = (
                f"Imported 144 MB PC-calibrated base LUT ('{filename}') directly into VRROOM Studio! "
                "Ready to chain 3-table OKLCH & wall curves."
            )
            return {"ok": True, "complete": True, "bytes": new_sz, "detail": self.status["last_msg"]}
        except Exception as exc:
            tmp_chunk_file.unlink(missing_ok=True)
            self.status["last_msg"] = f"Chunked LUT upload error at byte {offset:,}: {exc}"
            return {"ok": False, "detail": self.status["last_msg"]}

    async def import_uploaded_base_lut(self, upload_file: Any) -> dict[str, Any]:
        tmp_up = self.storage_dir / "tmp_uploaded_base_lut.3d"
        written = 0
        try:
            with tmp_up.open("wb") as dst:
                while True:
                    chunk = await upload_file.read(2 * 1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
                    written += len(chunk)
        except Exception as exc:
            tmp_up.unlink(missing_ok=True)
            self.status["last_msg"] = f"Base LUT upload failed after {written:,} bytes: {exc}"
            return {"ok": False, "detail": self.status["last_msg"]}

        if written != LUT_FULL_FILE_BYTES:
            tmp_up.unlink(missing_ok=True)
            self.status["last_msg"] = (
                f"Invalid LUT file size ({written:,} bytes) — expected exact 3-table 144 MB ({LUT_FULL_FILE_BYTES:,} bytes)."
            )
            return {"ok": False, "detail": self.status["last_msg"]}

        tmp_up.replace(self.base_lut_cache)
        self.status["has_base_lut"] = True
        fname = getattr(upload_file, "filename", "lut_lin_tables.3d") or "lut_lin_tables.3d"
        self.status["last_msg"] = (
            f"Imported 144 MB PC-calibrated base LUT ('{fname}') directly into VRROOM Studio! Ready to chain OKLCH & wall curves."
        )
        return {"ok": True, "bytes": written, "detail": self.status["last_msg"]}

    def get_job_snapshot(self) -> dict[str, Any]:
        snap = dict(self.job)
        if snap.get("running") and snap.get("kind") == "pull" and self._tmp_pull_path.exists():
            try:
                got = self._tmp_pull_path.stat().st_size
                pct = min(99, int(round((got / LUT_FULL_FILE_BYTES) * 100)))
                snap["progress_pct"] = pct
                snap["detail"] = (
                    f"Downloading 144 MB Base LUT from Pi via SCP: {got / (1024 * 1024):.1f} / 144.0 MB ({pct}%)..."
                )
            except OSError:
                pass
        return {**snap, "tuner": self.get_public_state()}

    def start_background_job(self, kind: str, coro: Any) -> dict[str, Any]:
        if self.job.get("running"):
            return {"ok": False, "already_running": True, "detail": self.job.get("detail", "A LUT job is already running.")}
        self.job = {
            "running": True,
            "done": False,
            "ok": True,
            "kind": kind,
            "detail": f"Starting {kind} job...",
            "progress_pct": 0,
        }

        async def _runner():
            try:
                res = await coro
                self.job["ok"] = bool(res.get("ok", False))
                self.job["detail"] = str(res.get("detail", "Completed"))
                self.job["progress_pct"] = 100 if self.job["ok"] else None
            except Exception as exc:
                self.status["last_msg"] = f"Background {kind} job crashed: {exc}"
                self.job["ok"] = False
                self.job["detail"] = self.status["last_msg"]
                self.job["progress_pct"] = None
            finally:
                self.job["running"] = False
                self.job["done"] = True

        asyncio.create_task(_runner())
        return {"ok": True, "started": True, "job": self.get_job_snapshot()}

    async def pull_base_lut_from_pi(self, force_refresh_orig: bool = False) -> dict[str, Any]:
        host = str(self.profile.get("hyperhdr_host", "192.168.1.145")).strip()
        port = str(self.profile.get("pi_ssh_port", 22))
        user = str(self.profile.get("pi_ssh_user", "root")).strip() or "pi"
        pw = str(self.profile.get("pi_ssh_password", ""))
        target_path = self.resolve_target_lut_path()
        needs_sudo = (user != "root" and target_path.startswith("/root/"))

        q_target = shlex.quote(target_path)
        q_orig = shlex.quote(f"{target_path}.factory_orig")
        q_pw = shlex.quote(pw)

        self.job["detail"] = f"Stage 1/2: Connecting over SSH to {user}@{host} to locate {target_path}..."

        # Avoid slow 144 MB SD-card duplication during initial pull unless Overwrite Backup is explicitly checked!
        # (.factory_orig is automatically preserved on the Pi right before Deploy overwrites target_path.)
        if needs_sudo:
            sdo_def = self._sudo_shell_helper(q_pw)
            if force_refresh_orig:
                prep_script = (
                    sdo_def
                    + f"if sdo test -f {q_target}; then "
                    + f"sdo cp -f {q_target} {q_orig} && "
                    + f"sdo cp -f {q_target} /tmp/vrroom_pull_stage.3d && "
                    + f"sdo chmod 644 /tmp/vrroom_pull_stage.3d && printf '\\nREADY:/tmp/vrroom_pull_stage.3d\\n'; "
                    + f"elif [ -f /usr/share/hyperhdr/lut/lut_lin_tables.3d ]; then "
                    + f"printf '\\nREADY:/usr/share/hyperhdr/lut/lut_lin_tables.3d\\n'; "
                    + f"else printf '\\nMISSING\\n'; fi"
                )
            else:
                prep_script = (
                    sdo_def
                    + f"if sdo test -f {q_orig}; then "
                    + f"sdo cp -f {q_orig} /tmp/vrroom_pull_stage.3d && "
                    + f"sdo chmod 644 /tmp/vrroom_pull_stage.3d && printf '\\nREADY:/tmp/vrroom_pull_stage.3d\\n'; "
                    + f"elif sdo test -f {q_target}; then "
                    + f"sdo cp -f {q_target} /tmp/vrroom_pull_stage.3d && "
                    + f"sdo chmod 644 /tmp/vrroom_pull_stage.3d && printf '\\nREADY:/tmp/vrroom_pull_stage.3d\\n'; "
                    + f"elif [ -f /usr/share/hyperhdr/lut/lut_lin_tables.3d ]; then "
                    + f"printf '\\nREADY:/usr/share/hyperhdr/lut/lut_lin_tables.3d\\n'; "
                    + f"else printf '\\nMISSING\\n'; fi"
                )
        else:
            if force_refresh_orig:
                prep_script = (
                    f"if [ -f {q_target} ]; then "
                    f"cp -f {q_target} {q_orig} && printf '\\nREADY:%s\\n' {q_target}; "
                    f"elif [ -f /usr/share/hyperhdr/lut/lut_lin_tables.3d ]; then "
                    f"printf '\\nREADY:/usr/share/hyperhdr/lut/lut_lin_tables.3d\\n'; "
                    f"else printf '\\nMISSING\\n'; fi"
                )
            else:
                prep_script = (
                    f"if [ -f {q_orig} ]; then "
                    f"printf '\\nREADY:%s\\n' {q_orig}; "
                    f"elif [ -f {q_target} ]; then "
                    f"printf '\\nREADY:%s\\n' {q_target}; "
                    f"elif [ -f /usr/share/hyperhdr/lut/lut_lin_tables.3d ]; then "
                    f"printf '\\nREADY:/usr/share/hyperhdr/lut/lut_lin_tables.3d\\n'; "
                    f"else printf '\\nMISSING\\n'; fi"
                )

        rc, out = await asyncio.to_thread(
            _pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", prep_script], pw, 180.0
        )
        if rc != 0:
            self.status["last_msg"] = self._format_ssh_failure(user, host, rc, out)
            return {"ok": False, "detail": self.status["last_msg"]}

        scp_src = ""
        for ln in out.splitlines():
            if "READY:" in ln:
                scp_src = ln.split("READY:", 1)[1].strip()
                break

        if not scp_src:
            self.status["last_msg"] = (
                f"SSH connected to {user}@{host}, no existing LUT at {target_path} (probe: {out[:120] or 'MISSING'}) — "
                "compiler will generate standalone 3-table LUT."
            )
            return {"ok": False, "pulled": False, "remote_path": target_path, "detail": self.status["last_msg"]}

        self._tmp_pull_path.unlink(missing_ok=True)
        self.job["detail"] = f"Stage 2/2: Downloading 144 MB LUT via SCP from {user}@{host}:{scp_src}..."
        scp_cmd = ["scp", "-P", port, *self._pi_ssh_opts(), f"{user}@{host}:{scp_src}", str(self._tmp_pull_path)]
        rc2, out2 = await asyncio.to_thread(_pty_exec_sync, scp_cmd, pw, 300.0)

        if needs_sudo and scp_src == "/tmp/vrroom_pull_stage.3d":
            sdo_cleanup = self._sudo_shell_helper(q_pw) + "sdo rm -f /tmp/vrroom_pull_stage.3d"
            await asyncio.to_thread(
                _pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", sdo_cleanup], pw, 15.0
            )

        if rc2 == 0 and self._tmp_pull_path.exists() and self._tmp_pull_path.stat().st_size == LUT_FULL_FILE_BYTES:
            self._tmp_pull_path.replace(self.base_lut_cache)
            self.status["has_base_lut"] = True
            ref_tag = " (refreshed .factory_orig backup!)" if force_refresh_orig else ""
            self.status["last_msg"] = f"Backed up 144 MB base LUT from {host}:{target_path}{ref_tag}!"
            return {"ok": True, "pulled": True, "remote_path": target_path, "detail": self.status["last_msg"]}

        got_sz = self._tmp_pull_path.stat().st_size if self._tmp_pull_path.exists() else 0
        self.status["last_msg"] = f"SCP pull incomplete (rc={rc2}, received {got_sz:,} bytes): {out2}"
        return {"ok": False, "detail": self.status["last_msg"]}

    async def compile_and_deploy_to_pi(self) -> dict[str, Any]:
        host = str(self.profile.get("hyperhdr_host", "192.168.1.145")).strip()
        port = str(self.profile.get("pi_ssh_port", 22))
        user = str(self.profile.get("pi_ssh_user", "root")).strip() or "pi"
        pw = str(self.profile.get("pi_ssh_password", ""))
        target = self.resolve_target_lut_path()
        svc_user = self.resolve_service_user()
        needs_sudo = (user != "root" and (target.startswith("/root/") or svc_user == "root"))

        if not self.base_lut_cache.exists() and pw:
            self.job["detail"] = "Stage 1/4: Pulling untouched base LUT from Pi before compiling..."
            await self.pull_base_lut_from_pi()

        self.job["detail"] = "Stage 2/4: Compiling 3-Table 144 MB Perceptual OKLCH + Wall Curve LUT..."
        self.job["progress_pct"] = 25
        comp = await self.compile_lut()
        try:
            await self.clear_live_override()
        except Exception:
            pass

        q_target = shlex.quote(target)
        q_orig = shlex.quote(f"{target}.factory_orig")
        q_zst = shlex.quote(f"{target}.zst")
        q_pw = shlex.quote(pw)
        q_svc_user = shlex.quote(svc_user)

        self.job["detail"] = f"Stage 3/4: Uploading compiled 144 MB LUT via SCP to {user}@{host}..."
        self.job["progress_pct"] = 55

        if needs_sudo:
            stage_remote = "/tmp/vrroom_deploy_stage.3d"
            scp_cmd = ["scp", "-P", port, *self._pi_ssh_opts(), str(self.compiled_lut_path), f"{user}@{host}:{stage_remote}"]
            rc_s, out_s = await asyncio.to_thread(_pty_exec_sync, scp_cmd, pw, 300.0)
            if rc_s != 0:
                self.status["last_msg"] = self._format_ssh_failure(user, host, rc_s, out_s)
                return {"ok": False, "detail": self.status["last_msg"]}

            self.job["detail"] = f"Stage 4/4: Installing LUT to {target} & restarting hyperhdr@{svc_user}..."
            self.job["progress_pct"] = 90
            install_script = (
                self._sudo_shell_helper(q_pw)
                + f"sdo mkdir -p $(dirname {q_target}) && "
                + f"if sdo test -f {q_target} && ! sdo test -f {q_orig}; then sdo cp -f {q_target} {q_orig}; fi && "
                + f"sdo rm -f {q_zst} && "
                + f"sdo mv -f {stage_remote} {q_target} && "
                + f"(sdo chown {q_svc_user}:{q_svc_user} {q_target} 2>/dev/null || true) && "
                + f"(sdo systemctl restart hyperhdr@{q_svc_user} 2>/dev/null || sdo systemctl restart hyperhdr@root 2>/dev/null || true)"
            )
            rc_i, out_i = await asyncio.to_thread(
                _pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", install_script], pw, 120.0
            )
            if rc_i != 0:
                self.status["last_msg"] = f"Sudo install to {target} failed (rc={rc_i}): {out_i}"
                return {"ok": False, "detail": self.status["last_msg"]}
        else:
            prep_cmd = (
                f"mkdir -p $(dirname {q_target}) && "
                f"if [ -f {q_target} ] && [ ! -f {q_orig} ]; then cp -f {q_target} {q_orig}; fi && "
                f"rm -f {q_zst}"
            )
            rc_m, out_m = await asyncio.to_thread(
                _pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", prep_cmd], pw, 120.0
            )
            if rc_m != 0:
                self.status["last_msg"] = self._format_ssh_failure(user, host, rc_m, out_m)
                return {"ok": False, "detail": self.status["last_msg"]}

            scp_cmd = ["scp", "-P", port, *self._pi_ssh_opts(), str(self.compiled_lut_path), f"{user}@{host}:{target}"]
            rc_s, out_s = await asyncio.to_thread(_pty_exec_sync, scp_cmd, pw, 300.0)
            if rc_s != 0:
                self.status["last_msg"] = f"SCP upload to {host}:{target} failed (rc={rc_s}): {out_s}"
                return {"ok": False, "detail": self.status["last_msg"]}

            self.job["detail"] = f"Stage 4/4: Restarting hyperhdr@{svc_user} service..."
            self.job["progress_pct"] = 92
            if user == "root":
                restart_script = f"systemctl restart hyperhdr@{q_svc_user} 2>/dev/null || systemctl restart hyperhdr@root 2>/dev/null || systemctl restart hyperhdr 2>/dev/null || true"
            else:
                restart_script = (
                    self._sudo_shell_helper(q_pw)
                    + f"sdo systemctl restart hyperhdr@{q_svc_user} 2>/dev/null || systemctl --user restart hyperhdr 2>/dev/null || true"
                )
            await asyncio.to_thread(_pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", restart_script], pw, 30.0)

        self.status["last_msg"] = (
            f"Deployed 144 MB 3-Table OKLCH LUT to {host}:{target} and restarted hyperhdr@{svc_user}!"
        )
        return {"ok": True, "detail": self.status["last_msg"], "compile": comp}
