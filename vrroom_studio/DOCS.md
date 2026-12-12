# VRROOM Studio v2.0.6 Documentation

## Two-Tab Workspace Architecture
1. **HDMI Matrix & Guard Tab:**
   - **Live Signal Flow Infogram:** Displays real-time HDMI 2.1 video & audio routing across RX0–RX3, TX0 (Main Sink), TX1 (Capture/Secondary Sink), `eARC AUDIO OUT` (Soundbar eARC port), and `HDMI AUDIO OUT` (720p/1080p AVR/Soundbar HDMI In).
   - **Automatic LG C4 Power-On Re-Lockdown:** Monitors LG C4 SSH reachability and setting drift (`eArcSupport`, `simplinkEnable`, `soundOutput`) so turning the TV off and back on automatically re-applies OSD-free lockdown (`external_optical` + `eArcSupport: off` + `SIMPLINK: off`).
   - **Soundbar eARC Preservation:** Keeps VRROOM CEC ON (`Audio System LA=1` + `archbr on`) so VRROOM's `eARC OUT` port wakes up and handshakes with Soundbar eARC ports while C4 SSH isolates the TV.
2. **Nonlinear Color Training Tab (`led_tuner.py`):**
   - **Configurable HyperHDR System & SSH Section:** Configure your HyperHDR device name (e.g., `Pi 3B`), IP address (`192.168.1.145`), JSON-RPC port (`8090`), Trixie / Legacy LUT directory preset, and SSH credentials either in Home Assistant's **Configuration** tab (`hyperhdr` section) or live inside the Web UI.
   - **5-Bar Perceptual Dimming Curves (`Ch 1` – `Ch 6`):** Streams a live 5-segment brightness pattern (`100%`, `75%`, `50%`, `25%`, `0%` black floor) to HyperHDR while calibrating monotonic cubic Hermite splines.
   - **30° Spectrum, White Point Mixer & Per-Table OKLCH Grading:** Calibrate all 12 hues at 30° intervals (`0° Red` to `330° Rose`) plus `White (D65)` and independent per-table `OKLCH` trims across all 3 HyperHDR LUT tables.
   - **3-Block 144 MB `.3d` LUT Compiler, 4 MB Chunked Uploader & SCP Deployer:** Upload PC-calibrated `.3d` base LUTs in Ingress-safe 4 MB chunks or pull over SCP, chain wall + OKLCH curves, and push directly to your HyperHDR Pi.
