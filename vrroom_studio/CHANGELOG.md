# Changelog

## 1.0.0 (2026-12-02)
- Initial release of **VRROOM Studio** for Home Assistant OS / Supervised.
- Persistent async TCP `2222` engine with `set ipinterrupt on` push telemetry.
- CTA-861 128/256-byte EDID header, checksum, and IEEE VSVDB capability inspector + HTTP CGI uploader (Slots 1–10).
- Embedded Home Assistant Ingress Web UI with matrix routing, HDR/LLDV controls, and live ASCII/Hex WebSocket console.
- Automatic Mosquitto MQTT Discovery (`sensor`, `select`, `button`) and native Home Assistant `vrroom_signal_change` Event Bus integration.
- Multi-architecture Docker BuildKit GitHub Actions workflow (`amd64` + `aarch64`).
