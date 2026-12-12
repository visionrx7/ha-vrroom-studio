import asyncio
import json
import logging
import os
import pty
import re
import select
import stat
import subprocess
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiohttp
from led_tuner import NonlinearLedTuner
from fastapi import FastAPI, HTTPException, Request, UploadFile, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

try:
    import aiomqtt
except ImportError:
    aiomqtt = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("vrroom_studio")

VRROOM_HOST = os.getenv("VRROOM_HOST", "192.168.1.65")
VRROOM_PORT = int(os.getenv("VRROOM_PORT", "2222"))
ENABLE_INTERRUPT = os.getenv("IP_INTERRUPT", "true").lower() == "true"
ENABLE_MQTT = os.getenv("ENABLE_MQTT", "false").lower() == "true"
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "15"))
AUTO_EARC_GUARD_DEFAULT = os.getenv("AUTO_EARC_GUARD", "false").lower() == "true"

LG_TV_HOST_DEFAULT = os.getenv("LG_TV_HOST", "")
LG_SSH_PORT_DEFAULT = int(os.getenv("LG_SSH_PORT", "22"))
LG_SSH_PASSWORD_DEFAULT = os.getenv("LG_SSH_PASSWORD", "alpine")

SUPERVISOR_TOKEN = os.getenv("SUPERVISOR_TOKEN", "")

MQTT_HOST = os.getenv("MQTT_HOST", "")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "")
MQTT_PASS = os.getenv("MQTT_PASS", "")

INPUT_LABELS = {
    "0": os.getenv("INPUT_0_NAME", "HDMI 0 (Shield)"),
    "1": os.getenv("INPUT_1_NAME", "HDMI 1 (PS4 Pro)"),
    "2": os.getenv("INPUT_2_NAME", "HDMI 2 (Batocera)"),
    "3": os.getenv("INPUT_3_NAME", "HDMI 3 (Retro Consoles)"),
}

COMMAND_ALIASES: dict[str, list[str]] = {
    "set hdr 0": ["set hdrcustom off", "set hdrdisable off"],
    "set hdr 1": ["set hdrcustom on"],
    "set hdr 2": ["set hdrcustomhlgonly on"],
    "set lldv on": ["set hdrcustom on"],
}

BACKUP_DIR = Path("/backup/vrroom_studio")
BACKUP_DIR.mkdir(parents=True, exist_ok=True)
DIAG_LOG_FILE = BACKUP_DIR / "diagnostic_events.jsonl"
GUARD_STATE_FILE = BACKUP_DIR / "guard_settings.json"
LG_CONFIG_FILE = BACKUP_DIR / "lg_c4_config.json"
LG_SSH_KEY_FILE = BACKUP_DIR / "lg_c4_webos_rsa"


def is_signal_dropped(val: str) -> bool:
    if not val:
        return True
    low = val.lower().strip()
    return (
        low in {"-", "—", "none", "off", "no signal", "0"}
        or "not connected" in low
        or "no signal" in low
        or low.startswith("off ")
        or "0x0" in low
        or low.startswith("splitter mode")
        or "no input routed" in low
    )


def parse_and_validate_edid(data: bytes) -> dict[str, Any]:
    if len(data) not in (128, 256):
        return {"valid": False, "error": f"Expected 128 or 256 bytes, got {len(data)} bytes."}
    if data[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return {"valid": False, "error": "Invalid EDID header magic bytes."}

    checksums = []
    for idx, offset in enumerate(range(0, len(data), 128)):
        block = data[offset : offset + 128]
        total = sum(block) % 256
        checksums.append({"block": idx, "checksum_hex": f"0x{block[127]:02X}", "ok": total == 0})
        if total != 0:
            return {"valid": False, "error": f"Block {idx} failed checksum (sum mod 256 = {total})."}

    raw_mfg = (data[8] << 8) | data[9]
    mfg = "".join(chr(((raw_mfg >> shift) & 0x1F) + ord("A") - 1) for shift in (10, 5, 0))
    product_code = f"0x{(data[10] | (data[11] << 8)):04X}"
    has_cta_ext = len(data) == 256 and data[128] == 0x02

    features = []
    if has_cta_ext:
        dtd_offset = data[130]
        pos = 132
        while pos < 128 + dtd_offset and pos < 255:
            header = data[pos]
            tag = (header >> 5) & 0x07
            length = header & 0x1F
            block_bytes = data[pos + 1 : pos + 1 + length]
            if tag == 0x07 and len(block_bytes) >= 1:
                ext_tag = block_bytes[0]
                if ext_tag == 0x06:
                    features.append("HDR Static Metadata (HDR10/HLG)")
                elif ext_tag == 0x01 and len(block_bytes) >= 4:
                    ieee = block_bytes[1] | (block_bytes[2] << 8) | (block_bytes[3] << 16)
                    if ieee == 0x00D046:
                        features.append("Dolby Vision / LLDV VSVDB")
                    elif ieee == 0x90848B:
                        features.append("HDR10+")
            elif tag == 0x03 and len(block_bytes) >= 3:
                ieee = block_bytes[0] | (block_bytes[1] << 8) | (block_bytes[2] << 16)
                if ieee == 0xC45DD8:
                    features.append("HDMI 2.1 Forum VSDB (FRL/VRR)")
            pos += 1 + length

    return {
        "valid": True,
        "bytes": len(data),
        "manufacturer": mfg,
        "product_code": product_code,
        "cta861_extension": has_cta_ext,
        "detected_capabilities": features,
        "checksums": checksums,
    }


def luna_cmd(uri: str, payload_obj: dict[str, Any]) -> str:
    compact = json.dumps(payload_obj, separators=(",", ":"))
    return f"luna-send -n 1 luna://{uri} '{compact}'"


def _run_pty_ssh_sync(cmd: list[str], password: str, timeout: float) -> tuple[int, str]:
    """Executes OpenSSH inside a real pseudo-terminal (PTY) and feeds password interactively just like PuTTY."""
    master_fd, slave_fd = pty.openpty()
    proc = None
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
                    chunk = os.read(master_fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                output_chunks.append(chunk)
                # Detect Dropbear / OpenSSH password prompt ("root@192.168.x.x's password:" or "Password:")
                if not pw_sent and b"password:" in buf.lower():
                    os.write(master_fd, (password + "\n").encode("utf-8"))
                    pw_sent = True
                    buf = b""
            if proc.poll() is not None:
                # Drain any remaining bytes in PTY buffer
                while True:
                    r2, _, _ = select.select([master_fd], [], [], 0.05)
                    if not r2:
                        break
                    try:
                        c2 = os.read(master_fd, 4096)
                        if not c2:
                            break
                        output_chunks.append(c2)
                    except OSError:
                        break
                break
        else:
            proc.kill()
            return 124, "SSH timed out (verify LG C4 IP is reachable and Homebrew SSH toggle is ON)"

        raw_text = b"".join(output_chunks).decode("utf-8", errors="replace")
        # Strip the echoed password prompt line from output
        cleaned_lines = [
            ln.strip("\r")
            for ln in raw_text.splitlines()
            if "password:" not in ln.lower() and not ln.strip().startswith("Warning: Permanently added")
        ]
        return proc.returncode or 0, "\n".join(cleaned_lines).strip()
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


class LGC4RootController:
    """Controls a rooted LG C4 OLED over Homebrew SSH (root / alpine) using native luna-send calls."""

    def __init__(self):
        self.config: dict[str, Any] = {
            "enabled": bool(LG_TV_HOST_DEFAULT),
            "host": LG_TV_HOST_DEFAULT,
            "ssh_port": LG_SSH_PORT_DEFAULT,
            "ssh_user": "root",
            "auth_mode": "password",  # Default to Homebrew Channel's standard root / alpine login!
            "password": LG_SSH_PASSWORD_DEFAULT or "alpine",
            "hdmi_input_app": "com.webos.app.hdmi1",
            "disable_earc_on_rx": True,
            "disable_simplink_on_rx": True,
            "detach_arc_speaker_on_rx": True,  # Switches soundOutput to muted tv_speaker so C4 stops driving HDMI 2 ARC!
            "force_hdmi2_on_rx": False,
            "restore_sound_target": "external_arc",
        }
        self.status: dict[str, Any] = {
            "reachable": False,
            "earc_support": "unknown",
            "simplink": "unknown",
            "sound_output": "unknown",
            "foreground_app": "unknown",
            "last_error": "",
            "last_action_msg": "Enter your LG C4 IP address and click 'Test SSH Connection'.",
            "last_action_ts": "",
            "has_ssh_key": LG_SSH_KEY_FILE.exists(),
        }
        self._ssh_lock = asyncio.Lock()
        self._load()

    def _load(self):
        if LG_CONFIG_FILE.exists():
            try:
                saved = json.loads(LG_CONFIG_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    self.config.update(saved)
            except Exception as exc:
                logger.debug("LG config load skipped: %s", exc)
        # Ensure we don't accidentally stick on 'key' mode if no key file was ever uploaded
        if self.config.get("auth_mode") == "key" and not LG_SSH_KEY_FILE.exists():
            self.config["auth_mode"] = "password"
        if not self.config.get("password"):
            self.config["password"] = "alpine"
        if LG_TV_HOST_DEFAULT and not self.config.get("host"):
            self.config["host"] = LG_TV_HOST_DEFAULT
            self.config["enabled"] = True
        self.status["has_ssh_key"] = LG_SSH_KEY_FILE.exists()

    def save_config(self, updates: dict[str, Any]):
        allowed = {
            "enabled",
            "host",
            "ssh_port",
            "ssh_user",
            "auth_mode",
            "password",
            "hdmi_input_app",
            "disable_earc_on_rx",
            "disable_simplink_on_rx",
            "detach_arc_speaker_on_rx",
            "force_hdmi2_on_rx",
            "restore_sound_target",
        }
        for k, v in updates.items():
            if k in allowed and v is not None:
                if k == "password" and str(v) == "":
                    continue
                self.config[k] = v
        if "private_key" in updates and str(updates["private_key"]).strip():
            key_txt = str(updates["private_key"]).replace("\r\n", "\n").strip() + "\n"
            LG_SSH_KEY_FILE.write_text(key_txt, encoding="utf-8")
            os.chmod(LG_SSH_KEY_FILE, stat.S_IRUSR | stat.S_IWUSR)
            self.config["auth_mode"] = "key"
        if self.config.get("host"):
            self.config["enabled"] = True
        self.status["has_ssh_key"] = LG_SSH_KEY_FILE.exists()
        LG_CONFIG_FILE.write_text(json.dumps(self.config, indent=2), encoding="utf-8")

    async def _exec_ssh(self, remote_cmd: str, timeout: float = 8.0) -> tuple[bool, str]:
        host = str(self.config.get("host", "")).strip()
        if not host:
            self.status["last_error"] = "LG C4 IP address is blank — enter your TV's IP first."
            self.status["last_action_msg"] = self.status["last_error"]
            return False, self.status["last_error"]

        port = str(self.config.get("ssh_port", 22))
        user = str(self.config.get("ssh_user", "root"))
        # Full Dropbear SSH compatibility (matches PuTTY KEX, hostkey, and password/keyboard-interactive auth!)
        ssh_opts = [
            "-p",
            port,
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "KexAlgorithms=+diffie-hellman-group14-sha1,diffie-hellman-group1-sha1",
            "-o",
            "HostKeyAlgorithms=+ssh-rsa,ssh-ed25519",
            "-o",
            "PubkeyAcceptedAlgorithms=+ssh-rsa,ssh-ed25519",
        ]

        use_key = self.config.get("auth_mode") == "key" and LG_SSH_KEY_FILE.exists()
        async with self._ssh_lock:
            try:
                if use_key:
                    cmd = [
                        "ssh",
                        "-o",
                        "BatchMode=yes",
                        "-i",
                        str(LG_SSH_KEY_FILE),
                        *ssh_opts,
                        f"{user}@{host}",
                        remote_cmd,
                    ]
                    proc = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
                    rc = proc.returncode or 0
                    out_s = (stdout.decode("utf-8", errors="replace") + "\n" + stderr.decode("utf-8", errors="replace")).strip()
                else:
                    pw = str(self.config.get("password") or "alpine")
                    cmd = [
                        "ssh",
                        "-o",
                        "PubkeyAuthentication=no",
                        "-o",
                        "PreferredAuthentications=password,keyboard-interactive",
                        "-o",
                        "NumberOfPasswordPrompts=1",
                        *ssh_opts,
                        f"{user}@{host}",
                        remote_cmd,
                    ]
                    rc, out_s = await asyncio.to_thread(_run_pty_ssh_sync, cmd, pw, timeout)

                self.status["last_action_ts"] = time.strftime("%H:%M:%S")
                if rc == 0:
                    self.status["reachable"] = True
                    self.status["last_error"] = ""
                    return True, out_s
                self.status["reachable"] = False
                err_msg = out_s or f"SSH exited with code {rc}"
                self.status["last_error"] = err_msg
                self.status["last_action_msg"] = f"SSH Error ({host}): {err_msg}"
                return False, err_msg
            except Exception as exc:
                self.status["reachable"] = False
                self.status["last_error"] = str(exc)
                self.status["last_action_msg"] = f"SSH Exception: {exc}"
                return False, str(exc)

    @staticmethod
    def _extract_json_line(block: str) -> dict[str, Any]:
        for ln in reversed(block.strip().splitlines()):
            ln_s = ln.strip()
            if ln_s.startswith("{") and ln_s.endswith("}"):
                try:
                    return json.loads(ln_s)
                except Exception:
                    continue
        return {}

    async def poll_tv_state(self, force: bool = False) -> dict[str, Any]:
        host = str(self.config.get("host", "")).strip()
        if not host or (not self.config.get("enabled") and not force):
            return self.get_public_state()

        # Prepend common webOS PATH dirs so luna-send is always found in non-login Dropbear shells
        path_prefix = "export PATH=/usr/bin:/usr/sbin:/bin:/sbin:$PATH ; "
        c1 = luna_cmd("com.webos.settingsservice/getSystemSettings", {"category": "sound", "keys": ["eArcSupport", "soundOutput"]})
        c2 = luna_cmd("com.webos.settingsservice/getSystemSettings", {"category": "other", "keys": ["simplinkEnable"]})
        c3 = luna_cmd("com.webos.applicationManager/getForegroundAppInfo", {})
        compound = f"{path_prefix}{c1} ; echo '---SPLIT---' ; {c2} ; echo '---SPLIT---' ; {c3}"

        ok, out = await self._exec_ssh(compound)
        if ok and out:
            chunks = out.split("---SPLIT---")
            if len(chunks) >= 1:
                s_json = self._extract_json_line(chunks[0])
                settings = s_json.get("settings", {})
                if "eArcSupport" in settings:
                    self.status["earc_support"] = settings["eArcSupport"]
                if "soundOutput" in settings:
                    self.status["sound_output"] = settings["soundOutput"]
            if len(chunks) >= 2:
                o_json = self._extract_json_line(chunks[1])
                if "simplinkEnable" in o_json.get("settings", {}):
                    self.status["simplink"] = o_json["settings"]["simplinkEnable"]
            if len(chunks) >= 3:
                a_json = self._extract_json_line(chunks[2])
                if "appId" in a_json:
                    self.status["foreground_app"] = a_json["appId"]
            self.status["last_action_msg"] = (
                f"OK ({self.status['last_action_ts']}) — C4 eARC={self.status['earc_support']}, "
                f"SIMPLINK={self.status['simplink']}, SoundOut={self.status['sound_output']}, App={self.status['foreground_app']}"
            )
        return self.get_public_state()

    async def apply_external_input_lockdown(self, force_send: bool = False) -> tuple[bool, str]:
        """Detaches LG C4 soundOutput to silent 'external_optical' (no Mute OSD!), turns eArcSupport OFF, and turns SIMPLINK OFF."""
        # Refresh state first so we only send luna-send for settings that aren't already locked (avoids LG OSD popups!)
        await self.poll_tv_state(force=True)

        cmds = ["export PATH=/usr/bin:/usr/sbin:/bin:/sbin:$PATH"]
        sound_patch: dict[str, Any] = {}
        if self.config.get("disable_earc_on_rx", True):
            if force_send or self.status.get("earc_support") != "off":
                sound_patch["eArcSupport"] = "off"
        if self.config.get("detach_arc_speaker_on_rx", True):
            # Use 'external_optical' instead of muted 'tv_speaker' so LG webOS NEVER pops up the periodic Mute/Volume OSD!
            if force_send or self.status.get("sound_output") != "external_optical":
                sound_patch["soundOutput"] = "external_optical"
        if sound_patch:
            cmds.append(
                luna_cmd("com.webos.settingsservice/setSystemSettings", {"category": "sound", "settings": sound_patch})
            )

        # Clear any lingering hardware Mute state left over from v1.5.0 so the floating LG Mute icon disappears permanently
        cmds.append(luna_cmd("com.webos.audio/setMuted", {"muted": False}))

        if self.config.get("disable_simplink_on_rx", True):
            if force_send or self.status.get("simplink") != "off":
                cmds.append(
                    luna_cmd("com.webos.settingsservice/setSystemSettings", {"category": "other", "settings": {"simplinkEnable": "off"}})
                )
        if self.config.get("force_hdmi2_on_rx", False):
            app_id = str(self.config.get("hdmi_input_app", "com.webos.app.hdmi2"))
            if force_send or self.status.get("foreground_app") != app_id:
                cmds.append(luna_cmd("com.webos.applicationManager/launch", {"id": app_id}))

        ok, out = await self._exec_ssh(" ; ".join(cmds))
        if ok:
            await self.poll_tv_state(force=True)
            self.status["last_action_msg"] = (
                f"LOCKED DOWN (OSD-Free Optical Sink @ {self.status['last_action_ts']}): C4 eArcSupport={self.status['earc_support']}, "
                f"SIMPLINK={self.status['simplink']}, SoundOut={self.status['sound_output']}"
            )
        return ok, out

    async def restore_tv_earc_mode(self) -> tuple[bool, str]:
        """Restores SIMPLINK, eArcSupport=on, and soundOutput=external_arc on LG C4 for built-in TV apps."""
        cmds = ["export PATH=/usr/bin:/usr/sbin:/bin:/sbin:$PATH"]
        if self.config.get("disable_simplink_on_rx", True):
            cmds.append(
                luna_cmd("com.webos.settingsservice/setSystemSettings", {"category": "other", "settings": {"simplinkEnable": "on"}})
            )
        sound_restore: dict[str, Any] = {}
        if self.config.get("disable_earc_on_rx", True):
            sound_restore["eArcSupport"] = "on"
        if self.config.get("detach_arc_speaker_on_rx", True):
            sound_restore["soundOutput"] = str(self.config.get("restore_sound_target", "external_arc"))
        if sound_restore:
            cmds.append(
                luna_cmd("com.webos.settingsservice/setSystemSettings", {"category": "sound", "settings": sound_restore})
            )
        if self.config.get("detach_arc_speaker_on_rx", True):
            cmds.append(luna_cmd("com.webos.audio/setMuted", {"muted": False}))

        ok, out = await self._exec_ssh(" ; ".join(cmds))
        if ok:
            await self.poll_tv_state(force=True)
            self.status["last_action_msg"] = (
                f"RESTORED TV eARC ({self.status['last_action_ts']}): C4 eArcSupport={self.status['earc_support']}, "
                f"SIMPLINK={self.status['simplink']}, SoundOut={self.status['sound_output']}"
            )
        return ok, out

    async def set_single_toggle(self, setting: str, enabled: bool) -> tuple[bool, str]:
        val = "on" if enabled else "off"
        prefix = "export PATH=/usr/bin:/usr/sbin:/bin:/sbin:$PATH ; "
        if setting == "earc":
            cmd = prefix + luna_cmd("com.webos.settingsservice/setSystemSettings", {"category": "sound", "settings": {"eArcSupport": val}})
        elif setting == "simplink":
            cmd = prefix + luna_cmd("com.webos.settingsservice/setSystemSettings", {"category": "other", "settings": {"simplinkEnable": val}})
        elif setting in ("hdmi1", "hdmi2"):
            app_id = f"com.webos.app.{setting}"
            cmd = prefix + luna_cmd("com.webos.applicationManager/launch", {"id": app_id})
        else:
            return False, f"Unknown setting {setting}"
        ok, out = await self._exec_ssh(cmd)
        if ok:
            await self.poll_tv_state(force=True)
        return ok, out

    async def show_fullscreen_swatch(self, hex_color: str) -> tuple[bool, str]:
        """Writes a fullscreen swatch HTML to /tmp on the rooted LG C4, serves it on 127.0.0.1:18099,
        and opens LG webOS Browser (automatically switching TV off HDMI 2 onto the pure swatch).
        """
        clean_hex = re.sub(r"[^0-9a-fA-F]", "", hex_color)[:6] or "ffffff"
        html_doc = (
            "<!doctype html><html><head><meta charset='utf-8'></head>"
            f"<body style='margin:0;width:100vw;height:100vh;background:#{clean_hex};overflow:hidden;'></body></html>"
        )
        target_url = f"http://127.0.0.1:18099/s.html?c={clean_hex}&t={int(time.time()*1000)}"
        launch = luna_cmd(
            "com.webos.applicationManager/launch",
            {"id": "com.webos.app.browser", "params": {"target": target_url}},
        )
        remote_script = (
            "export PATH=/usr/bin:/usr/sbin:/bin:/sbin:$PATH ; "
            "mkdir -p /tmp/vrswatch ; "
            f'printf %s "{html_doc}" > /tmp/vrswatch/s.html ; '
            "(busybox httpd -p 127.0.0.1:18099 -h /tmp/vrswatch 2>/dev/null || httpd -p 127.0.0.1:18099 -h /tmp/vrswatch 2>/dev/null || true) ; "
            + launch
        )
        return await self._exec_ssh(remote_script, timeout=7.0)

    async def show_fullscreen_5bars(self, hex_color: str) -> tuple[bool, str]:
        clean_hex = re.sub(r"[^0-9a-fA-F]", "", hex_color)[:6] or "ff2424"
        r = int(clean_hex[0:2], 16)
        g = int(clean_hex[2:4], 16)
        b = int(clean_hex[4:6], 16)
        cols = "".join(
            f"<div style='background:rgb({int(r*f)},{int(g*f)},{int(b*f)});border-left:3px solid #000'></div>"
            for f in (1.0, 0.75, 0.50, 0.25, 0.0)
        )
        html_doc = (
            "<!doctype html><html><head><meta charset='utf-8'></head>"
            f"<body style='margin:0;width:100vw;height:100vh;display:grid;grid-template-columns:repeat(5,1fr);background:#000;overflow:hidden;'>{cols}</body></html>"
        )
        target_url = f"http://127.0.0.1:18099/b.html?c={clean_hex}&t={int(time.time()*1000)}"
        launch = luna_cmd(
            "com.webos.applicationManager/launch",
            {"id": "com.webos.app.browser", "params": {"target": target_url}},
        )
        remote_script = (
            "export PATH=/usr/bin:/usr/sbin:/bin:/sbin:$PATH ; "
            "mkdir -p /tmp/vrswatch ; "
            f'printf %s "{html_doc}" > /tmp/vrswatch/b.html ; '
            "(busybox httpd -p 127.0.0.1:18099 -h /tmp/vrswatch 2>/dev/null || httpd -p 127.0.0.1:18099 -h /tmp/vrswatch 2>/dev/null || true) ; "
            + launch
        )
        return await self._exec_ssh(remote_script, timeout=7.0)

    async def close_swatch_to_hdmi(self) -> tuple[bool, str]:
        app_id = str(self.config.get("hdmi_input_app", "com.webos.app.hdmi2"))
        close_cmd = luna_cmd("com.webos.applicationManager/closeByAppId", {"id": "com.webos.app.browser"})
        open_cmd = luna_cmd("com.webos.applicationManager/launch", {"id": app_id})
        cmd = f"export PATH=/usr/bin:/usr/sbin:/bin:/sbin:$PATH ; {close_cmd} ; {open_cmd}"
        return await self._exec_ssh(cmd, timeout=6.0)

    def get_public_state(self) -> dict[str, Any]:
        safe_cfg = {k: v for k, v in self.config.items() if k != "password"}
        safe_cfg["password_set"] = bool(self.config.get("password"))
        return {"config": safe_cfg, "status": self.status}


class DiagnosticEngine:
    def __init__(self, log_path: Path):
        self.log_path = log_path
        self.events: deque[dict[str, Any]] = deque(maxlen=500)
        self.last_user_switch_ts: float = 0.0
        self.last_user_cmd: str = ""
        self.drop_timestamps: dict[str, deque[float]] = {
            "rx0": deque(maxlen=20),
            "rx1": deque(maxlen=20),
            "tx0": deque(maxlen=20),
            "tx1": deque(maxlen=20),
            "audout": deque(maxlen=20),
        }
        self._load_existing()

    def _load_existing(self):
        if not self.log_path.exists():
            return
        try:
            for ln in self.log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]:
                if ln.strip():
                    self.events.append(json.loads(ln))
        except Exception:
            pass

    def note_user_command(self, cmd: str):
        self.last_user_cmd = cmd
        if any(k in cmd.lower() for k in ("insel", "opmode", "hotplug", "reboot")):
            self.last_user_switch_ts = time.time()

    def record(
        self,
        severity: str,
        category: str,
        port: str,
        summary: str,
        old_val: str,
        new_val: str,
        hint: str,
        state_snapshot: dict[str, str],
    ) -> dict[str, Any]:
        now = time.time()
        evt = {
            "id": f"{int(now * 1000)}_{len(self.events)}",
            "ts": round(now, 3),
            "iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "severity": severity,
            "category": category,
            "port": port.upper(),
            "summary": summary,
            "old": old_val,
            "new": new_val,
            "hint": hint,
            "context": {
                "insel": state_snapshot.get("insel", ""),
                "opmode": state_snapshot.get("opmode", ""),
                "cec": state_snapshot.get("cec", ""),
            },
        }
        self.events.append(evt)
        try:
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(evt) + "\n")
        except Exception:
            pass
        return evt

    def clear(self):
        self.events.clear()
        if self.log_path.exists():
            self.log_path.unlink(missing_ok=True)

    def analyze_transition(
        self, key: str, old_val: str, new_val: str, state: dict[str, str]
    ) -> dict[str, Any] | None:
        if not old_val or old_val == new_val:
            return None
        now = time.time()

        if key == "insel":
            if (now - self.last_user_switch_ts) <= 8.0:
                return self.record(
                    "info", "switch", "MATRIX",
                    f"Commanded input switch: {old_val} -> {new_val}",
                    old_val, new_val, f"Triggered via '{self.last_user_cmd}'.", state,
                )
            return self.record(
                "critical", "uncommanded_switch", "MATRIX",
                f"Uncalled-for source change: insel {old_val} -> {new_val}",
                old_val, new_val, "Check VRROOM Autoswitch or LG SIMPLINK CEC.", state,
            )

        if key in ("rx0", "rx1", "tx0", "tx1", "audout", "aud0"):
            if key == "rx1" and state.get("opmode", "").startswith("0"):
                return None
            was_dropped = is_signal_dropped(old_val)
            now_dropped = is_signal_dropped(new_val)

            if not was_dropped and now_dropped:
                dq = self.drop_timestamps.setdefault(key, deque(maxlen=20))
                dq.append(now)
                recent_drops = sum(1 for t in dq if now - t <= 300)
                hints = []
                if key in ("tx0", "audout") or "FROM TV EARC" in old_val.upper():
                    hints.append(
                        "LG C4 HDMI 2 eARC/ARC reset! Make sure LG C4 SSH shows 'Online' above AND VRROOM TX0 Audio is muted ('set mutetx0audio on' + 'set earcforce hdmi')."
                    )
                if recent_drops >= 3:
                    hints.insert(0, f"FLAPPING ALERT ({recent_drops} drops in 5 min)!")
                if not hints:
                    hints.append("Source entered standby, changed resolution/refresh/HDR mode, or lost +5V HPD.")
                return self.record(
                    "critical" if recent_drops >= 2 else "warn", "dropout", key,
                    f"{key.upper()} signal lost (was: {old_val})", old_val, new_val, " ".join(hints), state,
                )

            if was_dropped and not now_dropped:
                dq = self.drop_timestamps.get(key)
                downtime = f" after {now - dq[-1]:.1f}s outage" if dq and len(dq) else ""
                return self.record(
                    "ok", "handshake", key,
                    f"{key.upper()} signal locked{downtime}: {new_val}",
                    old_val, new_val, "HDMI clock & infoframe lock established.", state,
                )

            return self.record(
                "info", "handshake", key,
                f"{key.upper()} stream changed: {new_val}",
                old_val, new_val, f"Previous mode: {old_val}.", state,
            )

        return None


HELPER_PRESETS: dict[str, dict[str, Any]] = {
    "family_hdmi1_soundbar": {
        "title": "Family-Proof Setup: TX0 → C4 HDMI 1 | Audio Out → Soundbar HDMI 1 | C4 HDMI 2 → Soundbar eARC",
        "category": "earc",
        "description": "Disables eARC Guard (leaves LG C4 eARC + SIMPLINK ON 24/7 for kids & TV apps!), locks VRROOM Audio Out to RX0–RX3 for Soundbar HDMI 1, mutes TX0/TX1 video-only feeds, and switches C4 to HDMI 1.",
        "commands": [
            "set earcforce hdmi",
            "set archbr on",
            "set mutetx0audio on",
            "set mutetx1audio on",
            "set tx1plus5 on",
            "get earcforce",
            "get mutetx0audio",
            "get mutetx1audio",
            "get status audout",
        ],
    },
    "family_tv_passthrough_audio": {
        "title": "Alternative Kid-Simplest Audio: Pass Shield/Console Audio Through C4 HDMI 1 → Soundbar eARC",
        "category": "earc",
        "description": "Unmutes TX0 audio so Shield/PS4/Batocera audio rides into C4 HDMI 1 and automatically passes out C4 HDMI 2 (eARC) to the Soundbar — nobody ever has to switch the Soundbar off eARC!",
        "commands": [
            "set mutetx0audio off",
            "set mutetx1audio on",
            "set tx1plus5 on",
            "get mutetx0audio",
            "get status tx0",
        ],
    },
    "lg_shield_earc_loop_fix": {
        "title": "Two-Ended LG C4 + VRROOM Lockdown (Soundbar eARC Compatible)",
        "category": "earc",
        "description": "1) Sets LG C4 SSH soundOutput=external_optical (silent), eArcSupport=off, SIMPLINK=off. 2) Sets VRROOM earcforce=hdmi, mutetx0audio=on, archbr=on, and keeps VRROOM CEC ON (Audio System LA=1) so VRROOM's eARC OUT port handshakes with your Soundbar!",
        "commands": [
            "set earcforce hdmi",
            "set mutetx0audio on",
            "set cec on",
            "set cecla 1",
            "set archbr on",
            "get earcforce",
            "get mutetx0audio",
            "get cec",
            "get status aud0",
            "get status audout",
        ],
    },
    "soundbar_earc_activate": {
        "title": "Activate VRROOM 'eARC OUT' Port -> Soundbar eARC Port",
        "category": "earc",
        "description": "Soundbars on eARC require HDMI-CEC (Audio System LA=1) to wake up! Enables VRROOM CEC + ARC HBR + earcforce=hdmi while keeping TX0 TV audio muted so sound flows cleanly into your soundbar's eARC port.",
        "commands": [
            "set cec on",
            "set cecla 1",
            "set earcforce hdmi",
            "set archbr on",
            "set mutetx0audio on",
            "get cec",
            "get earcforce",
            "get status audout",
        ],
    },
    "earc_tv_apps_mode": {
        "title": "Restore LG C4 Native TV Apps eARC Mode",
        "category": "earc",
        "description": "Re-enables SIMPLINK, eArcSupport=on, and soundOutput=external_arc on LG C4, and sets VRROOM earcforce=auto for built-in TV apps.",
        "commands": [
            "set earcforce auto",
            "set mutetx0audio off",
            "set cec on",
            "get earcforce",
            "get cec",
            "get status audout",
        ],
    },
    "shield_hdr10_stop_dv_cutouts": {
        "title": "Fix Shield DV Audio Cutouts (Force Clean HDR10 EDID — Strip DV Block)",
        "category": "dv",
        "description": "In Custom/Copy EDID mode, VRROOM passes LG C4's DV EDID to Shield, causing 594MHz 12-bit DV audio dropouts when DV is off on VRROOM. Switches to Automix with DV Flag OFF + HDR10 ON + HBR Audio so Shield outputs clean 10-bit HDR10 with zero audio cutouts.",
        "commands": [
            "set edidmode automix",
            "set ediddvflag off",
            "set edidhdrflag on",
            "set archbr on",
            "set hdrcustom off",
            "set hotplug",
        ],
    },
    "dolby_vision_lldv": {
        "title": "Enable Clean Player-Led Dolby Vision (LLDV) + HBR Audio",
        "category": "dv",
        "description": "If you want Dolby Vision ON on the Shield without cutouts: enables Automix LLDV + HDR10 flags and ARC HBR.",
        "commands": [
            "set edidmode automix",
            "set edidhdrflag on",
            "set ediddvflag on",
            "set archbr on",
            "set hdrcustom on",
            "set hotplug",
        ],
    },
    "vrr_4k120_gaming": {
        "title": "4K120 / VRR / ALLM FRL5 Gaming Mode",
        "category": "vrr",
        "description": "Configures 40Gbps FRL5 VRR Splitter/Passthrough and enables VRR + ALLM + FRL5 Automix EDID flags.",
        "commands": [
            "set opmode 2",
            "set edidmode automix",
            "set edidfrlflag on",
            "set edidfrlmode 5",
            "set edidvrrflag on",
            "set edidallmflag on",
            "set hotplug",
        ],
    },
    "frl4_cable_saver": {
        "title": "Fix 4K120 Black-Screen Dropouts (32Gbps FRL4 Cap)",
        "category": "vrr",
        "description": "Caps HDMI 2.1 link training at FRL4 (32Gbps) to eliminate dropouts on longer cables.",
        "commands": [
            "set edidmode automix",
            "set edidfrlflag on",
            "set edidfrlmode 4",
            "set edidvrrflag on",
            "set hotplug",
        ],
    },
    "hyperhdr_1080p_tx1": {
        "title": "HyperHDR Dual-Output (TX0 LG C4 + TX1 1080p USB Capture)",
        "category": "hyperhdr",
        "description": "Routes untouched 4K to LG C4 on TX0 while downscaling TX1 with muted TX1 audio & +5V force.",
        "commands": [
            "set opmode 3",
            "set scalemode auto",
            "set hdcp 14",
            "set mutetx1audio on",
            "set tx1plus5 on",
            "get opmode",
            "get status tx0",
            "get status tx1",
        ],
    },
    "hyperhdr_4k_clone": {
        "title": "HyperHDR 4K60 Split Mode (Mute TX1 Audio + Force TX1 +5V)",
        "category": "hyperhdr",
        "description": "Splits 4K60 to LG C4 (TX0) and your 4K60 USB capture card (TX1) while muting TX1 audio & pinning TX1 +5V.",
        "commands": [
            "set opmode 0",
            "set mutetx1audio on",
            "set tx1plus5 on",
            "get opmode",
            "get status tx0",
            "get status tx1",
        ],
    },
}


class VRROOMHub:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.connected = False
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.state: dict[str, str] = {}
        self.console_log: deque[dict[str, Any]] = deque(maxlen=250)
        self.diag = DiagnosticEngine(DIAG_LOG_FILE)
        self.lg = LGC4RootController()
        self.subscribers: set[WebSocket] = set()
        self._write_lock = asyncio.Lock()
        self._mqtt_queue: asyncio.Queue[tuple[str, str, bool]] = asyncio.Queue()

        self.guard_config = {
            "enabled": AUTO_EARC_GUARD_DEFAULT,
            "vrroom_lockdown_on_rx": True,
            "keep_vrroom_cec_for_soundbar": True,  # Keeps VRROOM CEC ON so VRROOM 'eARC OUT' handshakes with Soundbars!
            "control_lg_c4_ssh": True,
            "restore_earc_when_idle": False,        # Default OFF so pausing/home-screen on Shield never unlocks C4!
            "idle_delay_sec": 20.0,
        }
        self._load_guard_config()
        self.guard_clamped: bool | None = None
        self._was_lg_reachable: bool = False
        self._idle_restore_task: asyncio.Task | None = None
        self._tv_wake_task: asyncio.Task | None = None
        self._guard_lock = asyncio.Lock()

    def _load_guard_config(self):
        if GUARD_STATE_FILE.exists():
            try:
                saved = json.loads(GUARD_STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    self.guard_config.update(saved)
            except Exception:
                pass

    def save_guard_config(self, updates: dict[str, Any]):
        for k in (
            "enabled",
            "vrroom_lockdown_on_rx",
            "keep_vrroom_cec_for_soundbar",
            "control_lg_c4_ssh",
            "restore_earc_when_idle",
            "idle_delay_sec",
        ):
            if k in updates:
                self.guard_config[k] = updates[k]
        GUARD_STATE_FILE.write_text(json.dumps(self.guard_config, indent=2), encoding="utf-8")

    def is_any_rx_streaming(self) -> bool:
        rx0_live = not is_signal_dropped(self.state.get("rx0", ""))
        op = self.state.get("opmode", "0").strip()
        rx1_live = False if op.startswith(("0", "2")) else not is_signal_dropped(self.state.get("rx1", ""))
        return rx0_live or rx1_live

    def _lg_needs_relock(self) -> bool:
        """Detects when the LG C4 powered back on from standby and reverted its eARC, SIMPLINK, or SoundOut state."""
        if not (self.guard_config.get("control_lg_c4_ssh", True) and self.lg.config.get("host") and self.lg.status.get("reachable")):
            return False
        st = self.lg.status
        if self.lg.config.get("disable_earc_on_rx", True) and st.get("earc_support") == "on":
            return True
        if self.lg.config.get("disable_simplink_on_rx", True) and st.get("simplink") == "on":
            return True
        if self.lg.config.get("detach_arc_speaker_on_rx", True) and st.get("sound_output") in ("external_arc", "tv_speaker"):
            return True
        return False

    async def _delayed_tv_wake_relock(self):
        """Follow-up check 4s and 10s after TX0 hotplug wake so LG C4 webOS SSH daemon is ready to accept lockdown."""
        for wait_s in (4.0, 6.0):
            await asyncio.sleep(wait_s)
            if self.guard_config.get("enabled", True) and self.is_any_rx_streaming():
                await self.evaluate_earc_guard(force_reapply=True)

    async def evaluate_earc_guard(self, force_reapply: bool = False):
        """Locks VRROOM + Rooted LG C4 on RX start AND automatically re-engages whenever the LG C4 powers back ON."""
        if not self.guard_config.get("enabled", True):
            return

        async with self._guard_lock:
            rx_active = self.is_any_rx_streaming()

            if rx_active:
                if self._idle_restore_task and not self._idle_restore_task.done():
                    self._idle_restore_task.cancel()
                    self._idle_restore_task = None

                c4_reverted = self._lg_needs_relock()
                if self.guard_clamped is True and not force_reapply and not c4_reverted:
                    return

                self.guard_clamped = True
                actions_taken = []

                if self.connected and self.guard_config.get("vrroom_lockdown_on_rx", True):
                    cec_cmd = "set cec on" if self.guard_config.get("keep_vrroom_cec_for_soundbar", True) else "set cec off"
                    v_cmds = ["set earcforce hdmi", "set mutetx0audio on", "set archbr on", cec_cmd]
                    if self.guard_config.get("keep_vrroom_cec_for_soundbar", True):
                        v_cmds.append("set cecla 1")
                    v_cmds.extend(["get earcforce", "get mutetx0audio", "get cec"])
                    for cmd in v_cmds:
                        await self._send_raw(cmd)
                        await asyncio.sleep(0.05)
                    actions_taken.append(f"VRROOM: earcforce=hdmi, mutetx0audio=on, {cec_cmd.replace('set ', '')}")

                if self.guard_config.get("control_lg_c4_ssh", True) and self.lg.config.get("host"):
                    ok, detail = await self.lg.apply_external_input_lockdown(force_send=force_reapply or c4_reverted)
                    if ok:
                        actions_taken.append(
                            f"LG C4 SSH: eARC={self.lg.status['earc_support']}, CEC={self.lg.status['simplink']}, Sound={self.lg.status['sound_output']}"
                        )
                    else:
                        actions_taken.append(f"LG C4 SSH pending/offline: {detail}")
                        self._was_lg_reachable = False

                reason_lbl = "LG C4 Power-On Drift Detected — Re-Locked Automatically" if c4_reverted else "External Input Active: Locked VRROOM & LG C4"
                evt = self.diag.record(
                    "ok", "config", "LG-GUARD",
                    reason_lbl,
                    "tv_earc_mode", "external_hdmi_locked",
                    " | ".join(actions_taken) or "Guard locked.", self.state,
                )
                self._enqueue_mqtt("vrroom_studio/state/earc_guard", "clamped_hdmi", retain=True)
                await self._broadcast(
                    {"type": "guard", "guard": self.get_guard_status(), "lg": self.lg.get_public_state(), "diag_event": evt}
                )
            else:
                if (
                    self.guard_config.get("restore_earc_when_idle", False)
                    and self.guard_clamped is not False
                    and (self._idle_restore_task is None or self._idle_restore_task.done())
                ):
                    self._idle_restore_task = asyncio.create_task(self._delayed_earc_restore())

    async def _delayed_earc_restore(self):
        delay = float(self.guard_config.get("idle_delay_sec", 20.0))
        try:
            await asyncio.sleep(delay)
            async with self._guard_lock:
                if not self.guard_config.get("enabled", True) or self.is_any_rx_streaming():
                    return
                self.guard_clamped = False
                actions_taken = []

                if self.connected and self.guard_config.get("vrroom_lockdown_on_rx", True):
                    for cmd in ("set earcforce auto", "set mutetx0audio off", "set cec on", "get earcforce", "get mutetx0audio", "get cec"):
                        await self._send_raw(cmd)
                        await asyncio.sleep(0.05)
                    actions_taken.append("VRROOM: earcforce=auto, cec=on")

                if self.guard_config.get("control_lg_c4_ssh", True) and self.lg.config.get("host"):
                    ok, detail = await self.lg.restore_tv_earc_mode()
                    actions_taken.append("LG C4 SSH: Restored external_arc + eARC + SIMPLINK" if ok else f"LG SSH: {detail}")

                evt = self.diag.record(
                    "info", "config", "LG-GUARD",
                    f"RX0–RX3 Idle for {int(delay)}s: Restored LG C4 eARC & SIMPLINK for TV Apps",
                    "external_hdmi_locked", "tv_earc_mode",
                    " | ".join(actions_taken), self.state,
                )
                self._enqueue_mqtt("vrroom_studio/state/earc_guard", "standby_tv_earc", retain=True)
                await self._broadcast(
                    {"type": "guard", "guard": self.get_guard_status(), "lg": self.lg.get_public_state(), "diag_event": evt}
                )
        except asyncio.CancelledError:
            pass

    def get_guard_status(self) -> dict[str, Any]:
        return {
            **self.guard_config,
            "active_state": (
                "disabled"
                if not self.guard_config.get("enabled")
                else ("clamped_hdmi" if self.guard_clamped else "standby_tv_earc")
            ),
            "rx_streaming": self.is_any_rx_streaming(),
        }

    async def start(self) -> list[asyncio.Task]:
        tasks = [
            asyncio.create_task(self._tcp_loop(), name="vrroom_tcp"),
            asyncio.create_task(self._poll_loop(), name="vrroom_poll"),
        ]
        if ENABLE_MQTT and aiomqtt and MQTT_HOST:
            tasks.append(asyncio.create_task(self._mqtt_loop(), name="vrroom_mqtt"))
        return tasks

    async def _tcp_loop(self):
        backoff = 2
        was_connected = False
        while True:
            try:
                logger.info("Opening TCP socket to %s:%s", self.host, self.port)
                self.reader, self.writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port), timeout=8
                )
                self._configure_tcp_keepalive(self.writer)
                self.connected = True
                self._consecutive_tcp_failures = 0
                was_connected = True
                backoff = 2
                evt = self.diag.record(
                    "ok", "tcp", "LAN",
                    f"Connected to VRROOM TCP socket ({self.host}:{self.port})",
                    "disconnected", "connected", "Real-time IP interrupt stream active.", self.state,
                )
                await self._broadcast(
                    {"type": "connection", "connected": True, "host": self.host, "diag_event": evt}
                )
                self._enqueue_mqtt("vrroom_studio/availability", "online", retain=True)

                if ENABLE_INTERRUPT:
                    await self._send_raw("set ipinterrupt on")
                await self.refresh_telemetry()

                while self.reader and not self.reader.at_eof():
                    raw = await self.reader.readline()
                    if not raw:
                        break
                    line = raw.decode("ascii", errors="replace").strip()
                    if line:
                        await self._handle_incoming_line(line)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._consecutive_tcp_failures = getattr(self, "_consecutive_tcp_failures", 0) + 1
                logger.warning("VRROOM TCP disconnected (fail #%s): %s (retrying in %ss)", self._consecutive_tcp_failures, exc, backoff)
                if was_connected:
                    evt = self.diag.record(
                        "warn", "tcp", "LAN", f"VRROOM TCP socket dropped: {exc}",
                        "connected", "disconnected", "TCP Keepalive active; auto-watchdog will attempt HTTP CGI soft-reboot if port 2222 stays hung.", self.state,
                    )
                    await self._broadcast({"type": "diag", "event": evt})
                was_connected = False
                if self._consecutive_tcp_failures == 5:
                    await self.soft_reboot_vrroom(reason="Auto-Watchdog: TCP 2222 unresponsive for 5 retries")
            finally:
                self.connected = False
                self.writer = None
                self.reader = None
                self._enqueue_mqtt("vrroom_studio/availability", "offline", retain=True)
                await self._broadcast({"type": "connection", "connected": False, "host": self.host})

            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _poll_loop(self):
        while True:
            await asyncio.sleep(POLL_INTERVAL)
            if self.connected:
                try:
                    await self.refresh_telemetry(lightweight=ENABLE_INTERRUPT)
                except Exception:
                    pass
            if self.lg.config.get("enabled") and self.lg.config.get("host"):
                try:
                    lg_state = await self.lg.poll_tv_state()
                    now_reach = bool(self.lg.status.get("reachable"))
                    just_woke = now_reach and not self._was_lg_reachable
                    self._was_lg_reachable = now_reach
                    await self._broadcast({"type": "lg", "lg": lg_state})

                    # Auto Re-Lockdown when LG C4 powers back ON from standby or resets its eARC/CEC settings!
                    if now_reach and self.guard_config.get("enabled", True) and self.is_any_rx_streaming():
                        if just_woke or self._lg_needs_relock():
                            logger.info("LG C4 wake or setting drift detected — re-applying Lockdown automatically!")
                            await self.evaluate_earc_guard(force_reapply=True)
                except Exception:
                    pass

    def _update_register(self, key: str, val: str, analyze: bool = True) -> dict[str, Any] | None:
        key_clean = key.strip().lower().rstrip(":")
        val_clean = val.strip()
        if not key_clean or not val_clean:
            return None
        old_val = self.state.get(key_clean, "")
        if old_val != val_clean:
            self.state[key_clean] = val_clean
            self._enqueue_mqtt(f"vrroom_studio/state/{key_clean}", val_clean, retain=True)
            if key_clean == "insel":
                nums = re.findall(r"\d+", val_clean)
                if nums and nums[0] in INPUT_LABELS:
                    self._enqueue_mqtt("vrroom_studio/state/insel_tx0", f"{nums[0]}: {INPUT_LABELS[nums[0]]}", retain=True)
            diag_evt = self.diag.analyze_transition(key_clean, old_val, val_clean, self.state) if analyze else None
            if key_clean in {"rx0", "rx1", "tx0", "tx1", "audout", "insel", "opmode", "hdr"}:
                asyncio.create_task(self._fire_ha_event(key_clean, val_clean, diag_evt))
            if key_clean == "hdr":
                asyncio.create_task(_maybe_autosync_hyperhdr_hdr(val_clean))
            return diag_evt
        return None

    async def _handle_incoming_line(self, line: str):
        entry = {
            "ts": round(time.time(), 3),
            "dir": "rx",
            "ascii": line,
            "hex": line.encode("ascii", errors="replace").hex(" "),
        }
        self.console_log.append(entry)

        if ":" in line:
            key, val = line.split(":", 1)
        else:
            key, val = (line.split(" ", 1) + [""])[:2]

        key_norm = key.strip().lower()
        val_norm = val.strip()

        if val_norm.startswith("ff or not connected"):
            val_norm = "o" + val_norm
        elif val_norm.startswith("onnected"):
            val_norm = "c" + val_norm
        elif val_norm.startswith("K") and len(val_norm) > 1 and val_norm[1].isdigit():
            val_norm = "4" + val_norm

        diag_events = []
        if key_norm not in {"set", "get", "help", "commands", "usage"}:
            if evt := self._update_register(key_norm, val_norm, analyze=True):
                diag_events.append(evt)

        if key_norm == "audout" and val_norm:
            self._update_register("earc", val_norm, analyze=False)
        elif key_norm == "hdrcustom" and val_norm and not self.state.get("hdr"):
            self._update_register("hdr", f"Custom HDR: {val_norm}", analyze=False)

        if self.state.get("opmode", "").startswith("0") and not self.state.get("rx1"):
            self.state["rx1"] = "Splitter Mode (Follows RX0)"

        if key_norm in ("rx0", "rx1") and diag_events:
            asyncio.create_task(self.evaluate_earc_guard())
        elif key_norm == "tx0" and diag_events and not is_signal_dropped(val_norm) and self.is_any_rx_streaming():
            if self._tv_wake_task is None or self._tv_wake_task.done():
                self._tv_wake_task = asyncio.create_task(self._delayed_tv_wake_relock())

        await self._broadcast(
            {"type": "line", "entry": entry, "state": self.state, "guard": self.get_guard_status(), "diag_events": diag_events}
        )

    async def fetch_http_infopage(self):
        url = f"http://{self.host}/ssi/infopage.ssi"
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, timeout=5) as resp:
                    if resp.status != 200:
                        return
                    text = await resp.text(errors="replace")
                    data = json.loads(text)
        except Exception:
            return

        if not isinstance(data, dict):
            return

        diag_events = []
        for k, v in data.items():
            if isinstance(v, (str, int, float)) and str(v).strip():
                k_low = k.lower()
                if k_low == "earc":
                    continue
                val_s = str(v).strip()
                if val_s.startswith("ff or not connected"):
                    val_s = "o" + val_s
                elif val_s.startswith("onnected"):
                    val_s = "c" + val_s
                if evt := self._update_register(k_low, val_s, analyze=True):
                    diag_events.append(evt)

        if audout_v := str(data.get("AUDOUT", "")).strip():
            self._update_register("earc", audout_v, analyze=False)

        hdr_parts = [
            str(data.get(k, "")).strip()
            for k in ("HDR0", "HDR1", "HDR", "DV0")
            if str(data.get(k, "")).strip()
        ]
        if hdr_parts:
            self._update_register("hdr", " | ".join(dict.fromkeys(hdr_parts)), analyze=False)

        if self.state.get("opmode", "").startswith("0") and not self.state.get("rx1"):
            self.state["rx1"] = "Splitter Mode (Follows RX0)"

        await self.evaluate_earc_guard()
        await self._broadcast(
            {"type": "line", "state": self.state, "guard": self.get_guard_status(), "diag_events": diag_events}
        )

    async def _fire_ha_event(
        self, register: str, value: str, diag_evt: dict[str, Any] | None = None
    ):
        if not SUPERVISOR_TOKEN:
            return
        url = "http://supervisor/core/api/events/vrroom_signal_change"
        headers = {"Authorization": f"Bearer {SUPERVISOR_TOKEN}", "Content-Type": "application/json"}
        payload: dict[str, Any] = {"host": self.host, "register": register, "value": value}
        if diag_evt:
            payload["category"] = diag_evt["category"]
            payload["severity"] = diag_evt["severity"]
            payload["hint"] = diag_evt["hint"]
        try:
            async with aiohttp.ClientSession() as session:
                await session.post(url, headers=headers, json=payload, timeout=4)
        except Exception:
            pass

    async def _send_raw(self, clean: str):
        async with self._write_lock:
            if not self.writer or not self.connected:
                raise ConnectionError("VRROOM TCP socket is not currently connected.")
            wire = (clean + "\n").encode("ascii")
            self.writer.write(wire)
            await self.writer.drain()

        entry = {
            "ts": round(time.time(), 3),
            "dir": "tx",
            "ascii": clean,
            "hex": wire.hex(" "),
        }
        self.console_log.append(entry)
        await self._broadcast({"type": "line", "entry": entry, "state": self.state})

    def _parse_current_insel(self) -> tuple[str, str]:
        raw = self.state.get("insel", "0 4").strip()
        nums = re.findall(r"\d+", raw)
        if len(nums) >= 2:
            return nums[0], nums[1]
        if len(nums) == 1:
            return nums[0], "4"
        return "0", "4"

    async def send_command(self, cmd: str, user_initiated: bool = True):
        clean = cmd.strip()
        if not clean:
            return
        lower = clean.lower()
        if user_initiated:
            self.diag.note_user_command(lower)

        if lower == "get status":
            await self.refresh_telemetry()
            return

        if lower.startswith("set inseltx0 "):
            port = lower.split()[-1]
            _, cur_tx1 = self._parse_current_insel()
            op = self.state.get("opmode", "0").strip()
            tx1_target = "4" if op.startswith(("0", "2")) else cur_tx1
            await self._send_raw(f"set insel {port} {tx1_target}")
            await asyncio.sleep(0.05)
            await self._send_raw("get insel")
            return

        if lower.startswith("set inseltx1 "):
            port = lower.split()[-1]
            cur_tx0, _ = self._parse_current_insel()
            await self._send_raw(f"set insel {cur_tx0} {port}")
            await asyncio.sleep(0.05)
            await self._send_raw("get insel")
            return

        if lower in COMMAND_ALIASES:
            for mapped in COMMAND_ALIASES[lower]:
                await self._send_raw(mapped)
                await asyncio.sleep(0.06)
            return

        await self._send_raw(clean)

    @staticmethod
    def _configure_tcp_keepalive(writer: asyncio.StreamWriter):
        sock = writer.get_extra_info("socket")
        if sock is None:
            return
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if hasattr(socket, "TCP_KEEPIDLE"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 20)
            if hasattr(socket, "TCP_KEEPINTVL"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10)
            if hasattr(socket, "TCP_KEEPCNT"):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
        except Exception as exc:
            logger.debug("Could not set TCP keepalive options: %s", exc)

    async def soft_reboot_vrroom(self, reason: str = "Manual Soft-Reboot") -> tuple[bool, str]:
        detail = ""
        ok = False
        if self.connected and self.writer:
            try:
                await self._send_raw("set reboot")
                ok = True
                detail = "Sent 'set reboot' over TCP 2222 — VRROOM rebooting (~12s)."
            except Exception as exc:
                detail = f"TCP reboot write failed: {exc}"

        if not ok:
            try:
                async with aiohttp.ClientSession() as session:
                    for path in ("/cgi-bin/submit?cmd=set+reboot", "/cgi-bin/reboot.cgi"):
                        try:
                            async with session.get(f"http://{self.host}{path}", timeout=4) as resp:
                                if resp.status < 500:
                                    ok = True
                                    detail = f"Triggered VRROOM soft-reboot via HTTP {path} ({reason})."
                                    break
                        except Exception:
                            continue
            except Exception as exc:
                detail = f"HTTP fallback reboot failed: {exc}"

        evt = self.diag.record(
            "info" if ok else "warn",
            "tcp",
            "LAN",
            f"VRROOM Soft-Reboot ({reason}): {'SENT' if ok else 'UNREACHABLE'}",
            "",
            "set reboot",
            detail or "VRROOM unreachable on both TCP 2222 and HTTP 80 (requires physical power cycle).",
            self.state,
        )
        await self._broadcast({"type": "diag", "event": evt})
        return ok, detail or "VRROOM did not respond on TCP 2222 or HTTP 80."

    async def refresh_telemetry(self, lightweight: bool = False):
        await self.fetch_http_infopage()
        if lightweight and self.state.get("opmode"):
            commands = [
                "get insel",
                "get status rx0",
                "get status tx0",
                "get status tx1",
                "get status audout",
            ]
        else:
            commands = [
                "get ver",
                "get opmode",
                "get insel",
                "get cec",
                "get earcforce",
                "get mutetx0audio",
                "get mutetx1audio",
                "get hdcp",
                "get edidmode",
                "get hdrcustom",
                "get status rx0",
                "get status rx1",
                "get status tx0",
                "get status tx1",
                "get status tx0sink",
                "get status tx1sink",
                "get status aud0",
                "get status audout",
            ]
        for c in commands:
            if not self.connected:
                break
            await self._send_raw(c)
            await asyncio.sleep(0.075)
        await self.evaluate_earc_guard()

    def _enqueue_mqtt(self, topic: str, payload: str, retain: bool = False):
        if ENABLE_MQTT and self._mqtt_queue.qsize() < 500:
            self._mqtt_queue.put_nowait((topic, payload, retain))

    async def _mqtt_loop(self):
        device_block = {
            "identifiers": [f"vrroom_{self.host.replace('.', '_')}"],
            "name": "HDFury VRROOM",
            "manufacturer": "HDFury",
            "model": "VRROOM 8K HDMI 2.1",
            "configuration_url": f"http://{self.host}",
        }
        while True:
            try:
                async with aiomqtt.Client(
                    hostname=MQTT_HOST, port=MQTT_PORT,
                    username=MQTT_USER or None, password=MQTT_PASS or None,
                ) as client:
                    await self._publish_mqtt_discovery(client, device_block)
                    await client.subscribe("vrroom_studio/cmd/#")

                    async def publisher():
                        while True:
                            topic, payload, retain = await self._mqtt_queue.get()
                            await client.publish(topic, payload, retain=retain)

                    pub_task = asyncio.create_task(publisher())
                    try:
                        async for message in client.messages:
                            subtopic = str(message.topic).removeprefix("vrroom_studio/cmd/")
                            body = message.payload.decode("utf-8", errors="ignore").strip()
                            await self._handle_mqtt_command(subtopic, body)
                    finally:
                        pub_task.cancel()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("MQTT loop error: %s (reconnecting in 10s)", exc)
                await asyncio.sleep(10)

    async def _publish_mqtt_discovery(self, client: Any, device: dict[str, Any]):
        sensors = [
            ("rx0", "RX0 Input Signal", "mdi:video-input-hdmi"),
            ("tx0", "TX0 Output Signal", "mdi:television"),
            ("tx1", "TX1 Output Signal", "mdi:projector"),
            ("aud0", "HDMI Input Audio Stream", "mdi:surround-sound"),
            ("audout", "eARC / Audio Out Stream", "mdi:speaker-wireless"),
            ("insel", "VRROOM Input Routing", "mdi:video-switch"),
            ("mutetx0audio", "VRROOM Mute TX0 Audio", "mdi:volume-off"),
            ("mutetx1audio", "VRROOM Mute TX1 Audio", "mdi:volume-off"),
            ("earc_guard", "Auto eARC Loop Guard Status", "mdi:shield-check"),
        ]
        for key, name, icon in sensors:
            cfg = {
                "name": name, "unique_id": f"vrroom_{key}_{self.host}",
                "state_topic": f"vrroom_studio/state/{key}",
                "availability_topic": "vrroom_studio/availability",
                "icon": icon, "device": device,
            }
            await client.publish(f"homeassistant/sensor/vrroom_studio/{key}/config", json.dumps(cfg), retain=True)

        for sw_id, sw_name, icon in [
            ("earc_guard", "Auto LG C4 + VRROOM eARC Guard", "mdi:shield-lock"),
            ("lg_earc", "LG C4 eARC Support (Root SSH)", "mdi:television-speaker"),
            ("lg_simplink", "LG C4 SIMPLINK CEC (Root SSH)", "mdi:remote-tv"),
        ]:
            sw_cfg = {
                "name": sw_name, "unique_id": f"vrroom_sw_{sw_id}_{self.host}",
                "command_topic": f"vrroom_studio/cmd/{sw_id}",
                "state_topic": f"vrroom_studio/state/{sw_id}_enabled",
                "payload_on": "ON", "payload_off": "OFF",
                "availability_topic": "vrroom_studio/availability",
                "icon": icon, "device": device,
            }
            await client.publish(f"homeassistant/switch/vrroom_studio/{sw_id}/config", json.dumps(sw_cfg), retain=True)

        self._enqueue_mqtt("vrroom_studio/state/earc_guard_enabled", "ON" if self.guard_config.get("enabled") else "OFF", retain=True)

        options_list = [f"{idx}: {label}" for idx, label in INPUT_LABELS.items()]
        for tx in ("tx0", "tx1"):
            sel_cfg = {
                "name": f"{tx.upper()} Source Input", "unique_id": f"vrroom_select_{tx}_{self.host}",
                "command_topic": f"vrroom_studio/cmd/select_{tx}",
                "state_topic": f"vrroom_studio/state/insel_{tx}",
                "availability_topic": "vrroom_studio/availability",
                "options": options_list, "icon": "mdi:hdmi-port", "device": device,
            }
            await client.publish(f"homeassistant/select/vrroom_studio/{tx}/config", json.dumps(sel_cfg), retain=True)

    async def _handle_mqtt_command(self, subtopic: str, body: str):
        en = body.upper() == "ON"
        if subtopic in ("select_tx0", "select_tx1"):
            tx = subtopic.split("_")[1]
            port_idx = body.split(":", 1)[0].strip()
            if port_idx in INPUT_LABELS:
                await self.send_command(f"set insel{tx} {port_idx}", user_initiated=True)
                self._enqueue_mqtt(f"vrroom_studio/state/insel_{tx}", body, retain=True)
        elif subtopic == "earc_guard":
            self.save_guard_config({"enabled": en})
            self.guard_clamped = None
            self._enqueue_mqtt("vrroom_studio/state/earc_guard_enabled", "ON" if en else "OFF", retain=True)
            await self.evaluate_earc_guard(force_reapply=True)
        elif subtopic == "lg_earc":
            await self.lg.set_single_toggle("earc", en)
            self._enqueue_mqtt("vrroom_studio/state/lg_earc_enabled", "ON" if en else "OFF", retain=True)
            await self._broadcast({"type": "lg", "lg": self.lg.get_public_state()})
        elif subtopic == "lg_simplink":
            await self.lg.set_single_toggle("simplink", en)
            self._enqueue_mqtt("vrroom_studio/state/lg_simplink_enabled", "ON" if en else "OFF", retain=True)
            await self._broadcast({"type": "lg", "lg": self.lg.get_public_state()})
        elif subtopic == "raw":
            await self.send_command(body, user_initiated=True)

    async def _broadcast(self, message: dict[str, Any]):
        stale = set()
        for ws in list(self.subscribers):
            try:
                await ws.send_json(message)
            except Exception:
                stale.add(ws)
        self.subscribers -= stale


async def _maybe_autosync_hyperhdr_hdr(hdr_val: str):
    try:
        if not led_tuner.profile.get("auto_sync_hyperhdr_hdr", False):
            return
        low = (hdr_val or "").lower()
        if not low or is_signal_dropped(low):
            return
        is_hdr = any(tok in low for tok in ("hdr10", "hlg", "dolby", "dv", "lldv", "st2084", "bt2020", "custom hdr: on")) and "sdr" not in low
        is_sdr = ("sdr" in low) or (low in {"none", "off", "custom hdr: off"})
        if is_hdr and not led_tuner.status.get("hdr_tone_mapping"):
            await led_tuner.set_hyperhdr_hdr_mode(True, reason=f"VRROOM Auto-Sync ({hdr_val})")
        elif is_sdr and led_tuner.status.get("hdr_tone_mapping"):
            await led_tuner.set_hyperhdr_hdr_mode(False, reason=f"VRROOM Auto-Sync ({hdr_val})")
    except Exception as exc:
        logger.debug("Auto-sync HyperHDR HDR skipped: %s", exc)


hub = VRROOMHub(VRROOM_HOST, VRROOM_PORT)
led_tuner = NonlinearLedTuner(BACKUP_DIR)


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = await hub.start()
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="VRROOM Studio", version="2.0.6", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="/app/static"), name="static")


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    return FileResponse(
        "/app/static/index.html",
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
    )


@app.get("/api/state")
async def get_state():
    return {
        "version": "2.0.6",
        "connected": hub.connected,
        "host": hub.host,
        "port": hub.port,
        "inputs": INPUT_LABELS,
        "state": hub.state,
        "guard": hub.get_guard_status(),
        "lg": hub.lg.get_public_state(),
        "tuner": led_tuner.get_public_state(),
        "console": list(hub.console_log),
        "diagnostics": list(hub.diag.events),
        "presets": HELPER_PRESETS,
    }


@app.post("/api/guard")
async def update_guard_settings(payload: dict[str, Any]):
    hub.save_guard_config(payload)
    hub.guard_clamped = None
    await hub.evaluate_earc_guard(force_reapply=True)
    status = hub.get_guard_status()
    await hub._broadcast({"type": "guard", "guard": status, "lg": hub.lg.get_public_state()})
    return {"ok": True, "guard": status}


@app.post("/api/lg/config")
async def update_lg_config(payload: dict[str, Any]):
    hub.lg.save_config(payload)
    state = await hub.lg.poll_tv_state(force=True)
    await hub._broadcast({"type": "lg", "lg": state})
    if hub.lg.status.get("reachable") and hub.guard_config.get("enabled"):
        await hub.evaluate_earc_guard(force_reapply=True)
    return {"ok": state["status"]["reachable"], "lg": state, "detail": state["status"]["last_action_msg"]}


@app.post("/api/lg/action")
async def lg_manual_action(payload: dict[str, Any]):
    # Auto-save any host/password/toggles sent alongside the button press so user NEVER has to click Save first!
    if "config" in payload and isinstance(payload["config"], dict):
        hub.lg.save_config(payload["config"])

    action = str(payload.get("action", ""))
    if action == "lockdown":
        if hub.connected:
            cec_c = "set cec on" if hub.guard_config.get("keep_vrroom_cec_for_soundbar", True) else "set cec off"
            cmds_l = ["set earcforce hdmi", "set mutetx0audio on", "set archbr on", cec_c]
            if hub.guard_config.get("keep_vrroom_cec_for_soundbar", True):
                cmds_l.append("set cecla 1")
            cmds_l.extend(["get earcforce", "get mutetx0audio", "get cec"])
            for c in cmds_l:
                await hub.send_command(c, user_initiated=True)
                await asyncio.sleep(0.05)
        ok, out = await hub.lg.apply_external_input_lockdown(force_send=True)
    elif action == "swatch_exit":
        ok, out = await hub.lg.close_swatch_to_hdmi()
    elif action == "restore":
        if hub.connected:
            for c in ("set earcforce auto", "set mutetx0audio off", "set cec on", "get earcforce", "get mutetx0audio", "get cec"):
                await hub.send_command(c, user_initiated=True)
                await asyncio.sleep(0.05)
        ok, out = await hub.lg.restore_tv_earc_mode()
    elif action == "test":
        state = await hub.lg.poll_tv_state(force=True)
        ok = state["status"]["reachable"]
        out = state["status"]["last_action_msg"]
    elif action in ("earc_off", "earc_on"):
        ok, out = await hub.lg.set_single_toggle("earc", action.endswith("_on"))
    elif action in ("simplink_off", "simplink_on"):
        ok, out = await hub.lg.set_single_toggle("simplink", action.endswith("_on"))
    elif action in ("hdmi1", "hdmi2"):
        ok, out = await hub.lg.set_single_toggle(action, True)
    else:
        return JSONResponse(status_code=400, content={"ok": False, "detail": f"Unknown action '{action}'"})

    lg_pub = hub.lg.get_public_state()
    evt = hub.diag.record(
        "ok" if ok else "warn",
        "config",
        "LG-SSH",
        f"LG C4 Action '{action}': {'SUCCESS' if ok else 'FAILED'}",
        "",
        action,
        lg_pub["status"]["last_action_msg"] or out,
        hub.state,
    )
    await hub._broadcast({"type": "lg", "lg": lg_pub, "diag_event": evt})
    return {"ok": ok, "detail": lg_pub["status"]["last_action_msg"] or out, "raw": out, "lg": lg_pub}


@app.post("/api/command")
async def post_command(payload: dict[str, Any]):
    cmd = str(payload.get("command", "")).strip()
    if not cmd:
        raise HTTPException(status_code=400, detail="Command cannot be empty")
    try:
        await hub.send_command(cmd, user_initiated=True)
    except ConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"ok": True, "command": cmd}


@app.post("/api/helper/apply/{preset_id}")
async def apply_helper_preset(preset_id: str):
    preset = HELPER_PRESETS.get(preset_id)
    if not preset:
        raise HTTPException(status_code=404, detail=f"Unknown preset '{preset_id}'")
    if preset_id in ("family_hdmi1_soundbar", "family_tv_passthrough_audio"):
        hub.save_guard_config({"enabled": False})
        hub.guard_clamped = False
        if hub.lg.config.get("host"):
            await hub.lg.restore_tv_earc_mode()
            await hub.lg.set_single_toggle("hdmi1", True)
        await hub._broadcast({"type": "guard", "guard": hub.get_guard_status(), "lg": hub.lg.get_public_state()})
    elif preset_id == "lg_shield_earc_loop_fix" and hub.lg.config.get("host"):
        await hub.lg.apply_external_input_lockdown()
    elif preset_id == "earc_tv_apps_mode" and hub.lg.config.get("host"):
        await hub.lg.restore_tv_earc_mode()

    if hub.connected:
        hub.diag.note_user_command(f"preset:{preset_id}")
        for cmd in preset["commands"]:
            await hub.send_command(cmd, user_initiated=True)
            await asyncio.sleep(0.08)

    evt = hub.diag.record(
        "info", "config", "HELPER",
        f"Applied Setup Helper: {preset['title']}",
        "", ", ".join(preset["commands"]), preset["description"], hub.state,
    )
    await hub._broadcast({"type": "diag", "event": evt, "lg": hub.lg.get_public_state()})
    return {"ok": True, "preset": preset_id}


@app.get("/api/diagnostics")
async def get_diagnostics():
    return {"events": list(hub.diag.events)}


@app.post("/api/diagnostics/clear")
async def clear_diagnostics():
    hub.diag.clear()
    await hub._broadcast({"type": "diag_cleared"})
    return {"ok": True}


@app.get("/api/diagnostics/export")
async def export_diagnostics():
    report = {
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "vrroom_host": hub.host,
        "inputs": INPUT_LABELS,
        "guard": hub.get_guard_status(),
        "lg_c4": hub.lg.get_public_state(),
        "current_registers": hub.state,
        "diagnostic_events": list(hub.diag.events),
        "recent_console": list(hub.console_log),
    }
    return JSONResponse(
        content=report,
        headers={"Content-Disposition": f'attachment; filename="vrroom_diagnostics_{int(time.time())}.json"'},
    )


@app.post("/api/edid/inspect")
async def inspect_edid(file: UploadFile):
    raw = await file.read()
    return parse_and_validate_edid(raw)


@app.post("/api/edid/upload/{slot}")
async def upload_edid(slot: int, file: UploadFile):
    if not 1 <= slot <= 10:
        raise HTTPException(status_code=400, detail="Custom EDID slot must be 1..10")
    raw = await file.read()
    report = parse_and_validate_edid(raw)
    if not report["valid"]:
        raise HTTPException(status_code=422, detail=report["error"])

    url = f"http://{hub.host}/cgi-bin/edidupload.cgi?slot={slot}"
    try:
        async with aiohttp.ClientSession() as session:
            form = aiohttp.FormData()
            form.add_field("file", raw, filename=file.filename or f"custom_slot_{slot}.bin", content_type="application/octet-stream")
            async with session.post(url, data=form, timeout=12) as resp:
                if resp.status != 200:
                    raise HTTPException(status_code=502, detail=f"VRROOM HTTP CGI returned status {resp.status}")
    except aiohttp.ClientError as exc:
        raise HTTPException(status_code=502, detail=f"HTTP upload error: {exc}") from exc

    return {"ok": True, "slot": slot, "validation": report}


@app.post("/api/backup/snapshot")
async def save_snapshot():
    ts = time.strftime("%Y%m%d_%H%M%S")
    target = BACKUP_DIR / f"vrroom_snapshot_{ts}.json"
    snapshot = {
        "timestamp": ts,
        "vrroom_host": hub.host,
        "inputs": INPUT_LABELS,
        "guard": hub.get_guard_status(),
        "lg_c4": hub.lg.get_public_state(),
        "registers": hub.state,
        "recent_diagnostics": list(hub.diag.events)[-50:],
    }
    target.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    return {"ok": True, "file": str(target.name), "registers_saved": len(hub.state)}




@app.get("/api/tuner/state")
async def get_tuner_state():
    return led_tuner.get_public_state()


@app.post("/api/tuner/save")
async def save_tuner_profile(payload: dict[str, Any]):
    led_tuner.save_profile(payload)
    return {"ok": True, "tuner": led_tuner.get_public_state()}


@app.get("/api/tuner/export_profile")
async def export_tuner_profile():
    data = led_tuner.export_calibration_data()
    dev = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(data.get("hyperhdr_name", "pi3b"))).strip("_").lower() or "pi3b"
    return JSONResponse(
        content=data,
        headers={"Content-Disposition": f'attachment; filename="vrroom_color_profile_{dev}.json"'},
    )


@app.post("/api/tuner/import_profile")
async def import_tuner_profile(payload: dict[str, Any]):
    res = led_tuner.import_calibration_data(payload)
    return {**res, "tuner": led_tuner.get_public_state()}


@app.post("/api/tuner/test_rpc")
async def test_tuner_rpc(payload: dict[str, Any]):
    led_tuner.save_profile(payload)
    res = await led_tuner.test_hyperhdr_rpc()
    return {**res, "tuner": led_tuner.get_public_state()}


@app.post("/api/tuner/preview_bars")
async def tuner_preview_bars(payload: dict[str, Any]):
    led_tuner.save_profile(payload)
    d_idx = int(payload.get("diode_index", 0))
    pts = payload.get("curve_points")
    show_on_tv = bool(payload.get("show_on_lg_tv", False))
    diodes = led_tuner.profile.get("diodes", [])
    ch_hex = str(diodes[d_idx].get("color_hex", "#ff2424")).lstrip("#") if 0 <= d_idx < len(diodes) else "ff2424"

    if show_on_tv and hub.lg.config.get("host"):
        asyncio.create_task(hub.lg.show_fullscreen_5bars(ch_hex))

    try:
        return await led_tuner.preview_5bar_diode(d_idx, pts)
    except Exception as exc:
        return JSONResponse(status_code=502, content={"ok": False, "detail": str(exc)})


@app.post("/api/vrroom/reboot")
async def api_vrroom_soft_reboot():
    ok, detail = await hub.soft_reboot_vrroom(reason="User Toolbar Button")
    return {"ok": ok, "detail": detail}


@app.post("/api/tuner/reset_grabber")
async def tuner_reset_usb_grabber(payload: dict[str, Any] | None = None):
    if payload:
        led_tuner.save_profile(payload)
    res = await led_tuner.bounce_usb_grabber()
    return {**res, "tuner": led_tuner.get_public_state()}


@app.post("/api/tuner/preview_hue")
async def tuner_preview_hue(payload: dict[str, Any]):
    led_tuner.save_profile(payload)
    hue_id = str(payload.get("hue_id", "white"))
    mags = payload.get("magnitudes")
    preview_table_trim = bool(payload.get("preview_table_trim", False))
    show_on_tv = bool(payload.get("show_on_lg_tv", False))
    swatch_hex = str(payload.get("swatch_hex", "#ffffff")).lstrip("#")

    if show_on_tv and hub.lg.config.get("host"):
        asyncio.create_task(hub.lg.show_fullscreen_swatch(swatch_hex))

    try:
        return await led_tuner.preview_hue_swatch(hue_id, mags, preview_table_trim=preview_table_trim)
    except Exception as exc:
        return JSONResponse(status_code=502, content={"ok": False, "detail": str(exc)})


@app.get("/api/tuner/swatch/{hex_color}", response_class=HTMLResponse)
async def serve_castable_swatch(hex_color: str):
    clean = re.sub(r"[^0-9a-fA-F]", "", hex_color)[:6] or "ffffff"
    html = (
        "<!DOCTYPE html><html><head><title>VRROOM Reference Display</title></head>"
        f"<body id='swBody' onclick='document.documentElement.requestFullscreen?.()' "
        f"style='margin:0;width:100vw;height:100vh;background:#{clean};cursor:pointer;overflow:hidden;'>"
        "<div id='barsWrap' style='display:none;width:100vw;height:100vh;grid-template-columns:repeat(5,1fr);background:#000;'>"
        "<div id='cb0'></div><div id='cb1' style='border-left:4px solid #000'></div>"
        "<div id='cb2' style='border-left:4px solid #000'></div><div id='cb3' style='border-left:4px solid #000'></div>"
        "<div id='cb4' style='border-left:4px solid #000;background:#000'></div></div>"
        "<span id='swLbl' style='position:fixed;bottom:8px;right:10px;font-family:monospace;font-size:12px;color:rgba(255,255,255,0.45);text-shadow:0 1px 3px #000;'>"
        f"Click for Fullscreen / Cast this Tab to Shield (#{clean.upper()})"
        "</span></body></html>"
    )
    return HTMLResponse(html)

@app.post("/api/tuner/hdr_mode")
async def tuner_set_hdr_mode(payload: dict[str, Any]):
    if "profile" in payload and isinstance(payload["profile"], dict):
        led_tuner.save_profile(payload["profile"])
    enabled = bool(payload.get("enabled", False))
    res = await led_tuner.set_hyperhdr_hdr_mode(enabled, reason="UI Toggle")
    return {**res, "tuner": led_tuner.get_public_state()}


@app.post("/api/tuner/vrroom_hdr_force")
async def tuner_vrroom_hdr_force(payload: dict[str, Any]):
    force_on = bool(payload.get("enabled", False))
    cmd = "set hdrcustom on" if force_on else "set hdrcustom off"
    ok, detail = await hub.send_command(cmd)
    return {
        "ok": ok,
        "enabled": force_on,
        "detail": f"Sent '{cmd}' to VRROOM ({detail})" if ok else f"VRROOM command failed: {detail}",
    }


@app.get("/api/tuner/patterns")
async def tuner_list_patterns():
    return {"ok": True, "patterns": led_tuner.list_test_patterns()}


@app.post("/api/tuner/patterns/upload")
async def tuner_upload_pattern(file: UploadFile):
    res = await led_tuner.save_uploaded_pattern(file)
    return {**res, "tuner": led_tuner.get_public_state()}


@app.delete("/api/tuner/patterns/{name}")
async def tuner_delete_pattern(name: str):
    res = led_tuner.delete_test_pattern(name)
    return {**res, "tuner": led_tuner.get_public_state()}


@app.get("/api/tuner/patterns/file/{name}")
async def tuner_serve_pattern_file(name: str):
    clean = led_tuner._sanitize_pattern_name(name)
    target = led_tuner.patterns_dir / clean
    if not target.exists():
        return JSONResponse(status_code=404, content={"ok": False, "detail": "Pattern not found"})
    mime_map = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
        ".avif": "image/avif", ".mp4": "video/mp4", ".webm": "video/webm", ".mkv": "video/x-matroska",
    }
    return FileResponse(str(target), media_type=mime_map.get(target.suffix.lower(), "application/octet-stream"), filename=clean)


@app.get("/api/tuner/patterns/hdr10/{name}")
async def tuner_serve_hdr10_mp4(name: str):
    clean = led_tuner._sanitize_pattern_name(name)
    target = led_tuner.patterns_dir / "hdr10" / clean
    if not target.exists():
        return JSONResponse(status_code=404, content={"ok": False, "detail": "HDR10 MP4 not built yet"})
    return FileResponse(str(target), media_type="video/mp4", filename=clean)


@app.post("/api/tuner/patterns/build_hdr10")
async def tuner_build_hdr10_pattern(payload: dict[str, Any]):
    name = str(payload.get("name", "builtin_spectrum_gradient.png"))
    nits = int(payload.get("paper_white_nits", led_tuner.profile.get("hdr_paper_white_nits", 203)))
    led_tuner.save_profile({"hdr_paper_white_nits": nits})
    res = await led_tuner.encode_hdr10_mp4(name, paper_white_nits=nits)
    return {**res, "tuner": led_tuner.get_public_state()}


@app.post("/api/tuner/patterns/preview_leds")
async def tuner_preview_pattern_leds(payload: dict[str, Any]):
    led_tuner.save_profile(payload)
    name = str(payload.get("pattern_name", "builtin_spectrum_gradient.png"))
    apply_trim = bool(payload.get("preview_table_trim", True))
    res = await led_tuner.preview_custom_pattern_on_leds(name, apply_table_trim=apply_trim)
    return {**res, "tuner": led_tuner.get_public_state()}


@app.get("/api/tuner/pattern_viewer", response_class=HTMLResponse)
async def serve_fullscreen_pattern_viewer(name: str = "builtin_spectrum_gradient.png", mode: str = "sdr"):
    clean = led_tuner._sanitize_pattern_name(name)
    stem = Path(clean).stem
    hdr_name = f"{stem}_hdr10.mp4"
    has_hdr = (led_tuner.patterns_dir / "hdr10" / hdr_name).exists()
    is_vid = Path(clean).suffix.lower() in {".mp4", ".webm", ".mkv"}
    use_hdr_vid = (mode.lower() == "hdr10" and has_hdr)
    src_url = f"./patterns/hdr10/{hdr_name}" if use_hdr_vid else f"./patterns/file/{clean}"
    show_video_tag = use_hdr_vid or is_vid

    viewer_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>VRROOM Reference Test Pattern ({clean})</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; width: 100vw; height: 100vh; background: #000; color: #f8fafc; font-family: system-ui, monospace; overflow: hidden; display: flex; align-items: center; justify-content: center; }}
    img, video {{ width: 100vw; height: 100vh; object-fit: contain; display: block; background: #000; }}
    #hud {{ position: fixed; bottom: 12px; right: 14px; background: rgba(6, 10, 20, 0.82); border: 1px solid rgba(56, 189, 248, 0.45); border-radius: 8px; padding: 8px 12px; font-size: 12px; display: flex; gap: 10px; align-items: center; z-index: 20; backdrop-filter: blur(6px); transition: opacity 0.3s; }}
    body.hide-hud #hud {{ opacity: 0; pointer-events: none; }}
    .badge {{ padding: 2px 7px; border-radius: 999px; font-weight: 700; font-size: 11px; }}
    .hdr-ok {{ background: rgba(34, 197, 94, 0.25); color: #86efac; border: 1px solid #22c55e; }}
    .sdr-warn {{ background: rgba(245, 158, 11, 0.22); color: #fcd34d; border: 1px solid #f59e0b; }}
    button {{ background: #0284c7; color: #fff; border: none; border-radius: 5px; padding: 4px 9px; font-size: 11px; font-weight: 700; cursor: pointer; }}
    button.sec {{ background: #334155; }}
  </style>
</head>
<body ondblclick="document.documentElement.requestFullscreen?.()">
  {"<video id='patVid' src='" + src_url + "' autoplay loop muted playsinline></video>" if show_video_tag else "<img id='patImg' src='" + src_url + "' alt='Test Pattern' />"}
  <div id="hud">
    <span>Pattern: <strong>{clean}</strong> ({"10-bit BT.2020 PQ HDR10 Video" if use_hdr_vid else "SDR / Native Source"})</span>
    <span id="drBadge" class="badge sdr-warn">Checking Display HDR...</span>
    <button onclick="document.documentElement.requestFullscreen?.()">Fullscreen (F11)</button>
    <button class="sec" onclick="document.body.classList.add('hide-hud')" title="Press H or move mouse to top-left to restore">Hide HUD (H)</button>
  </div>
  <script>
    function checkHdrDisplay() {{
      const isHdr = window.matchMedia && window.matchMedia('(dynamic-range: high)').matches;
      const isRec2020 = window.matchMedia && window.matchMedia('(color-gamut: rec2020)').matches;
      const isP3 = window.matchMedia && window.matchMedia('(color-gamut: p3)').matches;
      const b = document.getElementById('drBadge');
      if (isHdr) {{
        b.className = 'badge hdr-ok';
        b.textContent = 'Display Link: HDR HIGH (' + (isRec2020 ? 'Rec.2020' : isP3 ? 'P3' : 'HDR10') + ')';
      }} else {{
        b.className = 'badge sdr-warn';
        b.textContent = 'Display Link: SDR (Win+Alt+B on PC for HDMI HDR)';
      }}
    }}
    checkHdrDisplay();
    setInterval(checkHdrDisplay, 2000);
    window.addEventListener('keydown', (e) => {{
      if (e.key === 'h' || e.key === 'H') document.body.classList.toggle('hide-hud');
      if (e.key === 'f' || e.key === 'F') document.documentElement.requestFullscreen?.();
    }});
  </script>
</body>
</html>"""
    return HTMLResponse(viewer_html)


@app.post("/api/tuner/clear")
async def tuner_clear_override(payload: dict[str, Any] | None = None):
    if payload:
        led_tuner.save_profile(payload)
    if hub.lg.config.get("host") and bool((payload or {}).get("close_lg_swatch", False)):
        asyncio.create_task(hub.lg.close_swatch_to_hdmi())
    try:
        return await led_tuner.clear_live_override()
    except Exception as exc:
        return JSONResponse(status_code=502, content={"ok": False, "detail": str(exc)})


@app.get("/api/tuner/ssh_pubkey")
async def tuner_get_ssh_pubkey():
    return led_tuner.get_or_create_ssh_pubkey()


@app.post("/api/tuner/test_ssh")
async def tuner_test_pi_ssh(payload: dict[str, Any]):
    led_tuner.save_profile(payload)
    res = await led_tuner.test_pi_ssh()
    return {**res, "tuner": led_tuner.get_public_state()}


@app.get("/api/tuner/job")
async def tuner_job_status():
    return led_tuner.get_job_snapshot()


@app.post("/api/tuner/pull_lut")
async def tuner_pull_lut(payload: dict[str, Any], async_job: int = 0):
    led_tuner.save_profile(payload)
    force_ref = bool(payload.get("force_refresh_orig", False))
    if async_job:
        return led_tuner.start_background_job("pull", led_tuner.pull_base_lut_from_pi(force_refresh_orig=force_ref))
    res = await led_tuner.pull_base_lut_from_pi(force_refresh_orig=force_ref)
    return {**res, "tuner": led_tuner.get_public_state()}


@app.post("/api/tuner/upload_base_lut_chunk")
async def tuner_upload_base_lut_chunk(
    request: Request,
    offset: int = 0,
    total: int = 150994944,
    name: str = "lut_lin_tables.3d",
):
    body = await request.body()
    res = await led_tuner.append_uploaded_base_lut_chunk(body, offset=offset, total_size=total, filename=name)
    return {**res, "tuner": led_tuner.get_public_state()}


@app.post("/api/tuner/upload_base_lut")
async def tuner_upload_base_lut(file: UploadFile):
    res = await led_tuner.import_uploaded_base_lut(file)
    return {**res, "tuner": led_tuner.get_public_state()}


@app.post("/api/tuner/compile")
async def tuner_compile_only(payload: dict[str, Any]):
    led_tuner.save_profile(payload)
    res = await led_tuner.compile_lut()
    return {**res, "tuner": led_tuner.get_public_state()}


@app.post("/api/tuner/deploy")
async def tuner_compile_and_deploy(payload: dict[str, Any], async_job: int = 0):
    led_tuner.save_profile(payload)
    if async_job:
        return led_tuner.start_background_job("deploy", led_tuner.compile_and_deploy_to_pi())
    res = await led_tuner.compile_and_deploy_to_pi()
    return {**res, "tuner": led_tuner.get_public_state()}


@app.get("/api/tuner/download_lut")
async def tuner_download_lut():
    if not led_tuner.compiled_lut_path.exists():
        await led_tuner.compile_lut()
    return FileResponse(
        str(led_tuner.compiled_lut_path),
        media_type="application/octet-stream",
        filename="lut_lin_tables.3d",
    )




@app.get("/api/ha/remotes")
async def list_ha_remotes():
    if not SUPERVISOR_TOKEN:
        return {"remotes": []}
    url = "http://supervisor/core/api/states"
    headers = {"Authorization": f"Bearer {SUPERVISOR_TOKEN}"}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=headers, timeout=5) as resp:
                if resp.status != 200:
                    return {"remotes": []}
                states = await resp.json()
        remotes = [
            {
                "entity_id": s["entity_id"],
                "name": s.get("attributes", {}).get("friendly_name", s["entity_id"]),
                "state": s.get("state", ""),
                "current_activity": s.get("attributes", {}).get("current_activity", ""),
            }
            for s in states
            if str(s.get("entity_id", "")).startswith("remote.")
        ]
        return {"remotes": remotes}
    except Exception:
        return {"remotes": []}


@app.post("/api/ha/shield_cmd")
async def send_ha_shield_cmd(payload: dict[str, Any]):
    if not SUPERVISOR_TOKEN:
        raise HTTPException(status_code=503, detail="SUPERVISOR_TOKEN unavailable")
    entity_id = str(payload.get("entity_id", "")).strip()
    if not entity_id:
        raise HTTPException(status_code=400, detail="Select a Shield remote.* entity first")
    action_type = str(payload.get("type", "key"))
    headers = {"Authorization": f"Bearer {SUPERVISOR_TOKEN}", "Content-Type": "application/json"}

    if action_type == "power":
        svc = "turn_off" if payload.get("current_state") == "on" else "turn_on"
        url = f"http://supervisor/core/api/services/remote/{svc}"
        body: dict[str, Any] = {"entity_id": entity_id}
    elif action_type == "app":
        url = "http://supervisor/core/api/services/remote/turn_on"
        body = {"entity_id": entity_id, "activity": str(payload.get("activity", ""))}
    else:
        url = "http://supervisor/core/api/services/remote/send_command"
        body = {"entity_id": entity_id, "command": str(payload.get("command", ""))}
        if payload.get("hold_secs"):
            body["hold_secs"] = float(payload["hold_secs"])

    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, json=body, timeout=5) as resp:
            return {"ok": resp.status < 400, "status": resp.status}


@app.get("/api/card/vrroom-family-card.js")
async def download_family_card_js():
    return FileResponse(
        "/app/static/vrroom-family-card.js",
        media_type="application/javascript",
        filename="vrroom-family-card.js",
    )


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    hub.subscribers.add(ws)
    await ws.send_json(
        {
            "type": "init",
            "version": "2.0.6",
            "connected": hub.connected,
            "host": hub.host,
            "inputs": INPUT_LABELS,
            "state": hub.state,
            "guard": hub.get_guard_status(),
            "lg": hub.lg.get_public_state(),
        "tuner": led_tuner.get_public_state(),
            "console": list(hub.console_log),
            "diagnostics": list(hub.diag.events),
            "presets": HELPER_PRESETS,
        }
    )
    try:
        while True:
            msg = await ws.receive_json()
            if cmd := msg.get("command"):
                await hub.send_command(str(cmd), user_initiated=True)
    except Exception:
        hub.subscribers.discard(ws)
