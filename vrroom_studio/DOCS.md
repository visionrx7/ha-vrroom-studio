# VRROOM Studio v2.0.0 Documentation

## Two-Tab Workspace Architecture
1. **HDMI Matrix & Guard Tab:**
   - **Live Signal Flow Infogram:** Displays real-time HDMI 2.1 video & audio routing across RX0–RX3, TX0 (Main Sink), TX1 (Capture/Secondary Sink), `eARC AUDIO OUT` (Soundbar eARC port), and `HDMI AUDIO OUT` (720p/1080p AVR/Soundbar HDMI In).
   - **Automatic LG C4 Power-On Re-Lockdown:** Monitors LG C4 SSH reachability and setting drift (`eArcSupport`, `simplinkEnable`, `soundOutput`) so turning the TV off and back on automatically re-applies OSD-free lockdown (`external_optical` + `eArcSupport: off` + `SIMPLINK: off`).
   - **Soundbar eARC Preservation:** Keeps VRROOM CEC ON (`Audio System LA=1` + `archbr on`) so VRROOM's `eARC OUT` port wakes up and handshakes with Soundbar eARC ports while C4 SSH isolates the TV.
2. **Nonlinear Color Training Tab (`led_tuner.py`):**
   - **5-Bar Perceptual Dimming Curves (`Ch 1` – `Ch 6`):** Streams a live 5-segment brightness pattern (`100%`, `75%`, `50%`, `25%`, `0%` black floor) to HyperHDR (`192.168.2.145:8090`) while calibrating monotonic cubic Hermite splines.
   - **30° Spectrum & White Point Mixer:** Calibrate all 12 hues at 30° intervals (`0° Red` to `330° Rose`) plus `White (D65)`—with both a Chrome Cast pop-out fullscreen swatch tab and direct SSH localhost swatch launch on a rooted LG C4.
   - **3-Block 144 MB `.3d` LUT Compiler & SCP Deployer:** Compiles HDR RGB, HDR YUV (with adjustable HDR Luminance Boost), and SDR YUV blocks on Home Assistant, backs up untouched `.factory_orig` LUTs on your Pi Zero W, uploads over SCP, and restarts HyperHDR.
