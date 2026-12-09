import asyncio
import base64
import json
import logging
import os
import pty
import select
import shlex
import struct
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
    master_fd, slave_fd = pty.openpty()
    output_chunks: list[bytes] = []
    pw_sent = False
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
            start_new_session=True,
        )
        os.close(slave_fd)
        slave_fd = -1

        deadline = time.monotonic() + timeout
        buf = b""
        while time.monotonic() < deadline:
            rlist, _, _ = select.select([master_fd], [], [], 0.15)
            if rlist:
                try:
                    data = os.read(master_fd, 8192)
                except OSError:
                    break
                if not data:
                    break
                buf += data
                output_chunks.append(data)
                if not pw_sent and b"password:" in buf.lower():
                    os.write(master_fd, (password + "\n").encode("utf-8"))
                    pw_sent = True
                    buf = b""
            if proc.poll() is not None:
                while True:
                    r2, _, _ = select.select([master_fd], [], [], 0.05)
                    if not r2:
                        break
                    try:
                        c2 = os.read(master_fd, 8192)
                        if not c2:
                            break
                        output_chunks.append(c2)
                    except OSError:
                        break
                break
        else:
            proc.kill()
            return 124, f"Command timed out after {int(timeout)}s"

        raw = b"".join(output_chunks).decode("utf-8", errors="replace")
        lines = [
            ln.strip("\r")
            for ln in raw.splitlines()
            if "password:" not in ln.lower() and not ln.strip().startswith("Warning: Permanently added")
        ]
        return proc.returncode or 0, "\n".join(lines).strip()
    finally:
        if slave_fd != -1:
            try:
                os.close(slave_fd)
            except OSError:
                pass
        try:
            os.close(master_fd)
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


class NonlinearLedTuner:
    """Nonlinear Emitter Curve + 30-Degree Hue Spectrum + Per-Table OKLCH Trainer & 3D LUT Compiler for HyperHDR."""

    def __init__(self, storage_dir: Path):
        self.storage_dir = storage_dir
        self.profile_path = storage_dir / "nonlinear_color_profile.json"
        self.base_lut_cache = storage_dir / "pi_base_lut_lin_tables.3d"
        self.compiled_lut_path = storage_dir / "lut_lin_tables.3d"
        self._lock = asyncio.Lock()

        self.profile: dict[str, Any] = {
            "hyperhdr_host": "192.168.2.145",
            "hyperhdr_rpc_port": 8090,
            "pi_ssh_port": 22,
            "pi_ssh_user": "root",
            "pi_ssh_password": "",
            "pi_service_mode": "root",
            "pi_lut_path": "/root/.hyperhdr/lut_lin_tables.3d",
            "hdr_luminance_boost": 1.00,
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
        }
        self.status: dict[str, Any] = {
            "rpc_connected": False,
            "led_count": 0,
            "has_base_lut": self.base_lut_cache.exists(),
            "detected_lut_path": "/root/.hyperhdr/lut_lin_tables.3d",
            "last_msg": "Ready — Select Root (/root/.hyperhdr) or User mode and click 'Connect HyperHDR (8090)'.",
            "compiling": False,
            "test_frame_active": False,
        }
        self._load()

    def _load(self):
        if self.profile_path.exists():
            try:
                saved = json.loads(self.profile_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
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
        self.status["has_base_lut"] = self.base_lut_cache.exists()
        self.status["detected_lut_path"] = self.resolve_target_lut_path()

    def resolve_target_lut_path(self) -> str:
        mode = str(self.profile.get("pi_service_mode", "root")).strip().lower()
        user = str(self.profile.get("pi_ssh_user", "pi")).strip() or "pi"
        if mode == "root":
            return "/root/.hyperhdr/lut_lin_tables.3d"
        if mode == "user":
            return "/root/.hyperhdr/lut_lin_tables.3d" if user == "root" else f"/home/{user}/.hyperhdr/lut_lin_tables.3d"
        custom = str(self.profile.get("pi_lut_path", "")).strip()
        return custom or "/root/.hyperhdr/lut_lin_tables.3d"

    def resolve_service_user(self) -> str:
        mode = str(self.profile.get("pi_service_mode", "root")).strip().lower()
        if mode == "root":
            return "root"
        user = str(self.profile.get("pi_ssh_user", "pi")).strip() or "pi"
        if mode == "custom" and str(self.profile.get("pi_lut_path", "")).startswith("/root/"):
            return "root"
        return user

    def save_profile(self, updates: dict[str, Any]):
        for k in (
            "hyperhdr_host",
            "hyperhdr_rpc_port",
            "pi_ssh_port",
            "pi_ssh_user",
            "pi_service_mode",
            "pi_lut_path",
            "hdr_luminance_boost",
            "active_table_key",
            "diodes",
            "palette",
        ):
            if k in updates and updates[k] is not None:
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

        if self.profile.get("pi_service_mode") in ("root", "user"):
            self.profile["pi_lut_path"] = self.resolve_target_lut_path()
        self.status["detected_lut_path"] = self.resolve_target_lut_path()
        self.profile_path.write_text(json.dumps(self.profile, indent=2), encoding="utf-8")

    def get_public_state(self) -> dict[str, Any]:
        safe_prof = {k: v for k, v in self.profile.items() if k != "pi_ssh_password"}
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
        host = str(self.profile.get("hyperhdr_host", "192.168.2.145")).strip()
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
            self.status["rpc_connected"] = bool(data.get("success", True))
            self.status["led_count"] = len(leds)
            host = self.profile.get("hyperhdr_host")
            self.status["last_msg"] = (
                f"Connected to HyperHDR @ {host}:{self.profile.get('hyperhdr_rpc_port')} "
                f"({len(leds)} WS2812 GPIO LEDs online | Target: {self.resolve_target_lut_path()})."
            )
            return {"ok": True, "led_count": len(leds), "detail": self.status["last_msg"]}
        except Exception as exc:
            self.status["rpc_connected"] = False
            self.status["last_msg"] = f"HyperHDR JSON-RPC connection failed ({self.profile.get('hyperhdr_host')}): {exc}"
            return {"ok": False, "detail": self.status["last_msg"]}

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
        self.status["last_msg"] = "Test frames OFF — Cleared HyperHDR overrides; WS2812 strip returned to live HDMI video."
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

    def _pi_ssh_opts(self) -> list[str]:
        return [
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "ConnectTimeout=6",
            "-o", "PreferredAuthentications=password,keyboard-interactive",
            "-o", "PubkeyAuthentication=no",
            "-o", "NumberOfPasswordPrompts=1",
        ]

    async def pull_base_lut_from_pi(self, force_refresh_orig: bool = False) -> dict[str, Any]:
        host = str(self.profile.get("hyperhdr_host", "192.168.2.145")).strip()
        port = str(self.profile.get("pi_ssh_port", 22))
        user = str(self.profile.get("pi_ssh_user", "root")).strip() or "pi"
        pw = str(self.profile.get("pi_ssh_password", ""))
        target_path = self.resolve_target_lut_path()
        needs_sudo = (user != "root" and target_path.startswith("/root/"))

        q_target = shlex.quote(target_path)
        q_pw = shlex.quote(pw)
        sudo_pfx = f"printf '%s\\n' {q_pw} | sudo -S -p '' " if needs_sudo else ""

        overwrite_clause = (
            f"{sudo_pfx}cp -f {q_target} {q_target}.factory_orig"
            if force_refresh_orig
            else f"if ! {sudo_pfx}test -f {q_target}.factory_orig; then {sudo_pfx}cp -f {q_target} {q_target}.factory_orig; fi"
        )

        if needs_sudo:
            prep_script = (
                f"if {sudo_pfx}test -f {q_target}; then "
                f"{overwrite_clause} && "
                f"{sudo_pfx}cp -f {q_target}.factory_orig /tmp/vrroom_pull_stage.3d && "
                f"{sudo_pfx}chmod 644 /tmp/vrroom_pull_stage.3d && echo 'READY:/tmp/vrroom_pull_stage.3d'; "
                f"elif [ -f /usr/share/hyperhdr/lut/lut_lin_tables.3d ]; then "
                f"echo 'READY:/usr/share/hyperhdr/lut/lut_lin_tables.3d'; "
                f"else echo 'MISSING'; fi"
            )
        else:
            prep_script = (
                f"if [ -f {q_target} ]; then "
                f"{overwrite_clause} && echo 'READY:'{q_target}'.factory_orig'; "
                f"elif [ -f /usr/share/hyperhdr/lut/lut_lin_tables.3d ]; then "
                f"echo 'READY:/usr/share/hyperhdr/lut/lut_lin_tables.3d'; "
                f"else echo 'MISSING'; fi"
            )

        rc, out = await asyncio.to_thread(
            _pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", prep_script], pw, 35.0
        )
        if rc != 0:
            self.status["last_msg"] = f"Pi SSH failed ({user}@{host}): {out}"
            return {"ok": False, "detail": self.status["last_msg"]}

        scp_src = ""
        for ln in out.splitlines():
            if "READY:" in ln:
                scp_src = ln.split("READY:", 1)[1].strip()
                break

        if not scp_src:
            self.status["last_msg"] = (
                f"SSH connected to {user}@{host}, no existing LUT at {target_path} — compiler will generate standalone 3-table LUT."
            )
            return {"ok": True, "pulled": False, "remote_path": target_path, "detail": self.status["last_msg"]}

        tmp_dl = self.storage_dir / "tmp_pull_lut.3d"
        scp_cmd = ["scp", "-P", port, *self._pi_ssh_opts(), f"{user}@{host}:{scp_src}", str(tmp_dl)]
        rc2, out2 = await asyncio.to_thread(_pty_exec_sync, scp_cmd, pw, 260.0)

        if needs_sudo and scp_src == "/tmp/vrroom_pull_stage.3d":
            await asyncio.to_thread(
                _pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", f"{sudo_pfx}rm -f /tmp/vrroom_pull_stage.3d"], pw, 10.0
            )

        if rc2 == 0 and tmp_dl.exists() and tmp_dl.stat().st_size == LUT_FULL_FILE_BYTES:
            tmp_dl.replace(self.base_lut_cache)
            self.status["has_base_lut"] = True
            ref_tag = " (replaced with new PC LUT!)" if force_refresh_orig else ""
            self.status["last_msg"] = f"Backed up 144 MB base LUT from {host}:{target_path}{ref_tag}!"
            return {"ok": True, "pulled": True, "remote_path": target_path, "detail": self.status["last_msg"]}

        self.status["last_msg"] = f"SCP pull incomplete (rc={rc2}): {out2}"
        return {"ok": False, "detail": self.status["last_msg"]}

    async def compile_and_deploy_to_pi(self) -> dict[str, Any]:
        host = str(self.profile.get("hyperhdr_host", "192.168.2.145")).strip()
        port = str(self.profile.get("pi_ssh_port", 22))
        user = str(self.profile.get("pi_ssh_user", "root")).strip() or "pi"
        pw = str(self.profile.get("pi_ssh_password", ""))
        target = self.resolve_target_lut_path()
        svc_user = self.resolve_service_user()
        needs_sudo = (user != "root" and (target.startswith("/root/") or svc_user == "root"))

        if not self.base_lut_cache.exists() and pw:
            await self.pull_base_lut_from_pi()

        comp = await self.compile_lut()
        try:
            await self.clear_live_override()
        except Exception:
            pass

        q_target = shlex.quote(target)
        q_pw = shlex.quote(pw)
        q_svc_user = shlex.quote(svc_user)

        if needs_sudo:
            stage_remote = "/tmp/vrroom_deploy_stage.3d"
            scp_cmd = ["scp", "-P", port, *self._pi_ssh_opts(), str(self.compiled_lut_path), f"{user}@{host}:{stage_remote}"]
            rc_s, out_s = await asyncio.to_thread(_pty_exec_sync, scp_cmd, pw, 300.0)
            if rc_s != 0:
                self.status["last_msg"] = f"SCP upload to {host}:{stage_remote} failed: {out_s}"
                return {"ok": False, "detail": self.status["last_msg"]}

            install_script = (
                f"printf '%s\\n' {q_pw} | sudo -S -p '' mkdir -p $(dirname {q_target}) && "
                f"printf '%s\\n' {q_pw} | sudo -S -p '' mv -f {stage_remote} {q_target} && "
                f"printf '%s\\n' {q_pw} | sudo -S -p '' chown root:root {q_target} && "
                f"(printf '%s\\n' {q_pw} | sudo -S -p '' systemctl restart hyperhdr@{q_svc_user} || "
                f"printf '%s\\n' {q_pw} | sudo -S -p '' systemctl restart hyperhdr@root || true)"
            )
            rc_i, out_i = await asyncio.to_thread(
                _pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", install_script], pw, 30.0
            )
            if rc_i != 0:
                self.status["last_msg"] = f"Sudo install to {target} failed: {out_i}"
                return {"ok": False, "detail": self.status["last_msg"]}
        else:
            mkdir_cmd = ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", f"mkdir -p $(dirname {q_target})"]
            rc_m, out_m = await asyncio.to_thread(_pty_exec_sync, mkdir_cmd, pw, 12.0)
            if rc_m != 0:
                self.status["last_msg"] = f"Compiled LUT locally (use Download .3d button), Pi SSH failed: {out_m}"
                return {"ok": False, "detail": self.status["last_msg"]}

            scp_cmd = ["scp", "-P", port, *self._pi_ssh_opts(), str(self.compiled_lut_path), f"{user}@{host}:{target}"]
            rc_s, out_s = await asyncio.to_thread(_pty_exec_sync, scp_cmd, pw, 300.0)
            if rc_s != 0:
                self.status["last_msg"] = f"SCP upload to {host}:{target} failed: {out_s}"
                return {"ok": False, "detail": self.status["last_msg"]}

            if user == "root":
                restart_script = f"systemctl restart hyperhdr@{q_svc_user} 2>/dev/null || systemctl restart hyperhdr@root 2>/dev/null || systemctl restart hyperhdr 2>/dev/null || true"
            else:
                restart_script = (
                    f"printf '%s\\n' {q_pw} | sudo -S -p '' systemctl restart hyperhdr@{q_svc_user} 2>/dev/null || "
                    f"systemctl --user restart hyperhdr 2>/dev/null || true"
                )
            await asyncio.to_thread(_pty_exec_sync, ["ssh", "-p", port, *self._pi_ssh_opts(), f"{user}@{host}", restart_script], pw, 20.0)

        self.status["last_msg"] = (
            f"Deployed 144 MB 3-Table OKLCH LUT to {host}:{target} and restarted hyperhdr@{svc_user}!"
        )
        return {"ok": True, "detail": self.status["last_msg"], "compile": comp}
