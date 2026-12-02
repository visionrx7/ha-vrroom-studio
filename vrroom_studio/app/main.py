import asyncio
import json
import logging
import os
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiohttp
from fastapi import FastAPI, HTTPException, UploadFile, WebSocket
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

try:
    import aiomqtt
except ImportError:
    aiomqtt = None

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("vrroom_studio")

VRROOM_HOST = os.getenv("VRROOM_HOST", "192.168.1.100")
VRROOM_PORT = int(os.getenv("VRROOM_PORT", "2222"))
ENABLE_INTERRUPT = os.getenv("IP_INTERRUPT", "true").lower() == "true"
ENABLE_MQTT = os.getenv("ENABLE_MQTT", "false").lower() == "true"
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "15"))
SUPERVISOR_TOKEN = os.getenv("SUPERVISOR_TOKEN", "")

MQTT_HOST = os.getenv("MQTT_HOST", "")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "")
MQTT_PASS = os.getenv("MQTT_PASS", "")

INPUT_LABELS = {
    "0": os.getenv("INPUT_0_NAME", "HDMI 0"),
    "1": os.getenv("INPUT_1_NAME", "HDMI 1"),
    "2": os.getenv("INPUT_2_NAME", "HDMI 2"),
    "3": os.getenv("INPUT_3_NAME", "HDMI 3"),
}

BACKUP_DIR = Path("/backup/vrroom_studio")
BACKUP_DIR.mkdir(parents=True, exist_ok=True)


def parse_and_validate_edid(data: bytes) -> dict[str, Any]:
    """Validates 128/256-byte CTA-861 EDID binary blocks and extracts summary metadata."""
    if len(data) not in (128, 256):
        return {
            "valid": False,
            "error": f"Expected 128 or 256 bytes, got {len(data)} bytes.",
        }
    if data[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return {
            "valid": False,
            "error": "Invalid EDID header magic bytes (expected 00 FF FF FF FF FF FF 00).",
        }

    checksums = []
    for idx, offset in enumerate(range(0, len(data), 128)):
        block = data[offset : offset + 128]
        total = sum(block) % 256
        checksums.append({"block": idx, "checksum_hex": f"0x{block[127]:02X}", "ok": total == 0})
        if total != 0:
            return {
                "valid": False,
                "error": f"Block {idx} failed checksum verification (sum mod 256 = {total}).",
            }

    raw_mfg = (data[8] << 8) | data[9]
    mfg = "".join(
        chr(((raw_mfg >> shift) & 0x1F) + ord("A") - 1) for shift in (10, 5, 0)
    )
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


class VRROOMHub:
    def __init__(self, host: str, port: int):
        self.host = host
        self.port = port
        self.connected = False
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.state: dict[str, str] = {}
        self.console_log: deque[dict[str, Any]] = deque(maxlen=250)
        self.subscribers: set[WebSocket] = set()
        self._write_lock = asyncio.Lock()
        self._mqtt_queue: asyncio.Queue[tuple[str, str, bool]] = asyncio.Queue()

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
        while True:
            try:
                logger.info("Opening TCP socket to %s:%s", self.host, self.port)
                self.reader, self.writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port), timeout=8
                )
                self.connected = True
                backoff = 2
                await self._broadcast({"type": "connection", "connected": True, "host": self.host})
                self._enqueue_mqtt("vrroom_studio/availability", "online", retain=True)

                if ENABLE_INTERRUPT:
                    await self.send_command("set ipinterrupt on")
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
                logger.warning("VRROOM TCP disconnected: %s (retrying in %ss)", exc, backoff)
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
                    await self.refresh_telemetry()
                except Exception as exc:
                    logger.debug("Periodic refresh skipped: %s", exc)

    async def _handle_incoming_line(self, line: str):
        entry = {
            "ts": round(time.time(), 3),
            "dir": "rx",
            "ascii": line,
            "hex": line.encode("ascii", errors="replace").hex(" "),
        }
        self.console_log.append(entry)

        key, val = (line.split(" ", 1) + [""])[:2]
        key_clean = key.strip().lower().rstrip(":")
        val_clean = val.strip()
        changed = False
        if val_clean and self.state.get(key_clean) != val_clean:
            self.state[key_clean] = val_clean
            changed = True
            self._enqueue_mqtt(f"vrroom_studio/state/{key_clean}", val_clean, retain=True)

        await self._broadcast({"type": "line", "entry": entry, "state": self.state})

        if changed and key_clean in {"rx0", "rx1", "tx0", "tx1", "earc", "insel", "opmode", "hdr"}:
            asyncio.create_task(self._fire_ha_event(key_clean, val_clean))

    async def _fire_ha_event(self, register: str, value: str):
        if not SUPERVISOR_TOKEN:
            return
        url = "http://supervisor/core/api/events/vrroom_signal_change"
        headers = {
            "Authorization": f"Bearer {SUPERVISOR_TOKEN}",
            "Content-Type": "application/json",
        }
        payload = {"host": self.host, "register": register, "value": value}
        try:
            async with aiohttp.ClientSession() as session:
                await session.post(url, headers=headers, json=payload, timeout=4)
        except Exception as exc:
            logger.debug("HA event post failed: %s", exc)

    async def send_command(self, cmd: str):
        clean = cmd.strip()
        if not clean:
            return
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

    async def refresh_telemetry(self):
        commands = [
            "get status",
            "get ver",
            "get opmode",
            "get insel",
            "get rx0",
            "get rx1",
            "get tx0",
            "get tx1",
            "get earc",
            "get audout",
            "get hdr",
            "get edidmode",
        ]
        for c in commands:
            if not self.connected:
                break
            await self.send_command(c)
            await asyncio.sleep(0.04)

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
                    hostname=MQTT_HOST,
                    port=MQTT_PORT,
                    username=MQTT_USER or None,
                    password=MQTT_PASS or None,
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
            ("earc", "eARC Audio Stream", "mdi:speaker-wireless"),
            ("opmode", "Operation Mode", "mdi:tune-variant"),
        ]
        for key, name, icon in sensors:
            cfg = {
                "name": name,
                "unique_id": f"vrroom_{key}_{self.host}",
                "state_topic": f"vrroom_studio/state/{key}",
                "availability_topic": "vrroom_studio/availability",
                "icon": icon,
                "device": device,
            }
            await client.publish(
                f"homeassistant/sensor/vrroom_studio/{key}/config",
                json.dumps(cfg),
                retain=True,
            )

        options_list = [f"{idx}: {label}" for idx, label in INPUT_LABELS.items()]
        for tx in ("tx0", "tx1"):
            sel_cfg = {
                "name": f"{tx.upper()} Source Input",
                "unique_id": f"vrroom_select_{tx}_{self.host}",
                "command_topic": f"vrroom_studio/cmd/select_{tx}",
                "state_topic": f"vrroom_studio/state/insel_{tx}",
                "availability_topic": "vrroom_studio/availability",
                "options": options_list,
                "icon": "mdi:hdmi-port",
                "device": device,
            }
            await client.publish(
                f"homeassistant/select/vrroom_studio/{tx}/config",
                json.dumps(sel_cfg),
                retain=True,
            )

        for btn_id, btn_name, icon in [
            ("hotplug", "Trigger Hotplug Reset", "mdi:restart"),
            ("reboot", "Reboot VRROOM", "mdi:power-cycle"),
        ]:
            btn_cfg = {
                "name": btn_name,
                "unique_id": f"vrroom_btn_{btn_id}_{self.host}",
                "command_topic": f"vrroom_studio/cmd/{btn_id}",
                "availability_topic": "vrroom_studio/availability",
                "icon": icon,
                "device": device,
            }
            await client.publish(
                f"homeassistant/button/vrroom_studio/{btn_id}/config",
                json.dumps(btn_cfg),
                retain=True,
            )

    async def _handle_mqtt_command(self, subtopic: str, body: str):
        if subtopic in ("select_tx0", "select_tx1"):
            tx = subtopic.split("_")[1]
            port_idx = body.split(":", 1)[0].strip()
            if port_idx in INPUT_LABELS:
                await self.send_command(f"set insel{tx} {port_idx}")
                self._enqueue_mqtt(f"vrroom_studio/state/insel_{tx}", body, retain=True)
        elif subtopic == "hotplug":
            await self.send_command("set hotplug")
        elif subtopic == "reboot":
            await self.send_command("set reboot")
        elif subtopic == "raw":
            await self.send_command(body)

    async def _broadcast(self, message: dict[str, Any]):
        stale = set()
        for ws in list(self.subscribers):
            try:
                await ws.send_json(message)
            except Exception:
                stale.add(ws)
        self.subscribers -= stale


hub = VRROOMHub(VRROOM_HOST, VRROOM_PORT)


@asynccontextmanager
async def lifespan(app: FastAPI):
    tasks = await hub.start()
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="VRROOM Studio", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="/app/static"), name="static")


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    return FileResponse("/app/static/index.html")


@app.get("/api/state")
async def get_state():
    return {
        "connected": hub.connected,
        "host": hub.host,
        "port": hub.port,
        "inputs": INPUT_LABELS,
        "state": hub.state,
        "console": list(hub.console_log),
    }


@app.post("/api/command")
async def post_command(payload: dict[str, Any]):
    cmd = str(payload.get("command", "")).strip()
    if not cmd:
        raise HTTPException(status_code=400, detail="Command cannot be empty")
    try:
        await hub.send_command(cmd)
    except ConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"ok": True, "command": cmd}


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
            form.add_field(
                "file",
                raw,
                filename=file.filename or f"custom_slot_{slot}.bin",
                content_type="application/octet-stream",
            )
            async with session.post(url, data=form, timeout=12) as resp:
                if resp.status != 200:
                    raise HTTPException(
                        status_code=502,
                        detail=f"VRROOM HTTP CGI returned status {resp.status}",
                    )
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
        "registers": hub.state,
    }
    target.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    return {"ok": True, "file": str(target.name), "registers_saved": len(hub.state)}


@app.get("/api/backup/list")
async def list_snapshots():
    files = sorted(
        [p.name for p in BACKUP_DIR.glob("vrroom_snapshot_*.json")],
        reverse=True,
    )
    return {"snapshots": files}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    hub.subscribers.add(ws)
    await ws.send_json(
        {
            "type": "init",
            "connected": hub.connected,
            "host": hub.host,
            "inputs": INPUT_LABELS,
            "state": hub.state,
            "console": list(hub.console_log),
        }
    )
    try:
        while True:
            msg = await ws.receive_json()
            if cmd := msg.get("command"):
                await hub.send_command(str(cmd))
    except Exception:
        hub.subscribers.discard(ws)
