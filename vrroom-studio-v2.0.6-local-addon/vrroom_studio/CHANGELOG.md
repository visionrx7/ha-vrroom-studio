# Changelog

## 2.0.6 (2026-12-11)
- **Silent / Live HDMI Calibration Mode (`Auto-Push Swatch to LEDs` Toggle):** Uncheck **Auto-Push Swatch to LEDs** (or click **Live HDMI / Custom Image Mode**) to freely click any 30° Training Hue, adjust Emitter Faders, tweak Swatch or Table OKLCH trims, or drag 5-bar dimming curve knots **without** sending synthetic solid-color JSON-RPC overrides to HyperHDR — keeping your live HDMI source, movie, or custom gradient active on the USB grabber the entire time.
- **Custom Test Pattern Studio (Upload + Built-in Gradients + True 10-Bit BT.2020 PQ HDR10 `.mp4` Generator):** Upload custom test patterns (`.png`, `.jpg`, `.webp`, `.gif`, `.bmp`, `.avif`, `.mp4`, `.webm`, `.mkv`) or pick from 3 built-in precision gradient charts (`360° Spectrum + Grayscale`, `RGBW Continuous Ramps + 5-Bar`, `12-Hue 30° Border + Cinema Skin/Shadow`), open them in a Fullscreen Reference Viewer with a live HDMI HDR Link Detector, convert any image in 1 click into a real **10-bit HEVC Main10 BT.2020 SMPTE-ST.2084 PQ HDR10 `.mp4`** video loop (automatically mirrored to `/share/vrroom_test_patterns/` and `http://<HA_IP>:8099/api/tuner/patterns/...` for NVIDIA Shield VLC/Kodi & PC HDMI), or simulate any custom pattern through your live in-memory 3D LUT cube on HyperHDR's LEDs.
- **HyperHDR `HDRTONEMAPPING` Live Toggle + Optional Auto-Sync from VRROOM HDMI HDR Detection:** Displays whether HyperHDR's USB grabber is currently reading **HDR LUT Table 1/0** (`HDRTONEMAPPING: ON`) vs **SDR LUT Table 2** (`HDRTONEMAPPING: OFF`), provides a 1-click toggle + optional **Auto-Sync HDR Mode from VRROOM** whenever VRROOM detects HDR10/HLG/Dolby Vision vs SDR on HDMI, and includes a 1-click VRROOM hardware `hdrcustom` InfoFrame toggle.

## 2.0.5 (2026-12-11)
- **Fixed Docker Container `/dev/tty` `Permission denied (publickey,password)` (`SSH_ASKPASS` + `sshpass` + 1-Click Ed25519 Key Generator):** Inside Docker containers (`init: false`), `setsid()` in a Python PTY cannot acquire a controlling `/dev/tty`, causing OpenSSH's `readpassphrase()` to fail to open `/dev/tty` and immediately abort password auth with `Permission denied (publickey,password)`. Replaced PTY password injection with native OpenSSH `SSH_ASKPASS_REQUIRE=force` + `sshpass -e` fallback (passes passwords directly via environment/pipe with zero `/dev/tty` dependency, zero character-escaping issues, and instant non-interactive auth), plus a 1-click **Generate SSH Key** button for passwordless Ed25519 key auth.
- **Explicit Password Diagnostics & Whitespace Guard:** Displays exact password length (`pw_len=N`) if authentication is ever rejected so blank vs. mistyped passwords are immediately distinguishable, and preserves leading/trailing password characters cleanly.

## 2.0.4 (2026-12-11)
- **Host Network Stack + Alpine OpenSSH 10 PQ-KEX & MTU Fix (`host_network: true`):** Enabled `host_network: true` so VRROOM Studio shares the exact same Home Assistant host network stack as the HA CLI (avoiding Docker bridge NAT asymmetric-NIC routing and MTU drops), and added explicit classic `KexAlgorithms` (`sntrup761x25519-sha512@openssh.com,curve25519-sha256,ecdh-sha2-nistp256,diffie-hellman-group14-sha256`) + `IPQoS=throughput` so Alpine 3.24's OpenSSH 10 large `mlkem768` post-quantum ClientHello never triggers `kex_exchange_identification: read: Connection reset by peer` against Raspberry Pi `sshd` daemons.
- **1-Click Calibration Profile Export & Import (`.json`):** Added **Export Profile (.json)** and **Import Profile (.json)** buttons in the Nonlinear Color Training toolbar so all 5-bar diode curves, 30° spectrum swatches, and per-table OKLCH trims can be backed up or restored on your PC in one click.

## 2.0.3 (2026-12-10)
- **Native Home Assistant Configuration Section for HyperHDR (`hyperhdr`):** Added a dedicated **HyperHDR System & SSH Credentials** section (`name`, `host`, `rpc_port`, `service_mode`, `lut_path`, `ssh_port`, `ssh_user`, `ssh_password`) to VRROOM Studio's Home Assistant **Configuration** tab (`config.yaml` + `translations/en.yaml`), with smart two-way diff sync against live Web UI edits.
- **Configurable HyperHDR Device Name & Dynamic Header/Target Labels:** Replaced the static `(HyperHDR @ Pi Zero W)` header and hardcoded `192.168.2.145` stage description with live-updating **HyperHDR Device Name** (default `Pi 3B`), dynamic host/IP badges, SSH port input, and saved-password status indicators across all headers, buttons, and status messages.
- **Includes All `v2.0.2` Ingress & SSH Fixes:** Retains `36 × 4 MB` Ingress-safe chunked `Upload PC .3d`, PTY line-discipline & exit-code fixes for `Pull from Pi`, 1-click `Test SSH` diagnostics, and background job progress polling.

## 2.0.2 (2026-12-10)
- **4 MB Chunked `Upload PC .3d` (Fixes Home Assistant Ingress 16 MB Limit):** Sliced browser `.3d` uploads into `36 × 4 MB` binary chunks (`POST /api/tuner/upload_base_lut_chunk`) with live MB/% progress so Home Assistant's `aiohttp` Ingress proxy never rejects 144 MB files with `"Maximum request body size 16777216 exceeded"`.
- **Fixed SSH PTY Line-Discipline & Exit-Code Bugs (`Pull from Pi`):** Fixed two PTY bugs in `_pty_exec_sync()` where OpenSSH's no-newline `password:` prompt caused same-line `READY:...` output to be stripped as part of the password prompt line, and where `OSError (EIO)` on child exit skipped `proc.wait()` (masking `rc=255` SSH auth errors as `rc=0`).
- **Trixie `pi` Passwordless/Password `sudo` + `Test Pi SSH` Button + Async Job Polling:** Added 1-click **Test Pi SSH** diagnostics, seamless `sudo -n` / `sudo -S` support when logging in as `pi` on Debian Trixie (where `root` password SSH is disabled by default), zero-SD-write fast SCP pulls, and 1s background job polling (`GET /api/tuner/job`) so long SCP transfers never hit Home Assistant Ingress's 60-second HTTP timeout.

## 2.0.1 (2026-12-10)
- **HyperHDR v22 Debian Trixie Presets:** Added `Trixie v22 Root (/root/.config/HyperHDR)` and `Trixie v22 User (/home/<user>/.config/HyperHDR)` built-in service & LUT path presets alongside legacy `.hyperhdr` paths, plus automatic `.3d.zst` override cleanup on deploy so HyperHDR v22 always loads your newly compiled `.3d` table.
- **180s Pi microSD Backup Timeout Fix:** Raised `pull_base_lut_from_pi()` SSH `.factory_orig` copy timeout from `35s` to `180s` (and SCP timeout to `300s`), fixing false `"no existing LUT"` errors when duplicating `144 MB` LUT files onto Raspberry Pi 3B microSD cards.
- **Direct Browser `Upload PC .3d` Importer:** Added a 1-click **Upload PC `.3d`** button (`POST /api/tuner/upload_base_lut`) next to *Pull from Pi* so you can upload a merged `144 MB` `lut_lin_tables.3d` straight from your PC into VRROOM Studio's base LUT cache (`● Cached` badge) without waiting on Pi SD-card copies.

## 2.0.0 (2026-12-08)
- **Per-Table Perceptual OKLCH Color Engine (`led_tuner.py`):** Added Björn Ottosson `OKLab` / `OKLCH` Lightness (`L`), Chroma (`C`), Hue Offset (`H°`), and Midtone Contrast sliders independently for all 3 HyperHDR LUT tables (`Table 2: YUV SDR`, `Table 1: YUV HDR`, and `Table 0: RGB / MJPEG HDR & PicCap`) plus per-30°-swatch OKLCH fine-tuning sliders.
- **Root GPIO vs. Standard User HyperHDR Selector:** Added `Root GPIO WS2812 (/root/.hyperhdr)` vs `Standard User (/home/<user>/.hyperhdr)` selector—supports both direct `root` SSH and non-root (`pi`) SSH with `sudo` staging, automatic `hyperhdr@root` / `hyperhdr@<user>` systemd restarts, and an `Overwrite Backup` checkbox for pulling new PC-calibrated `.3d` LUTs.
- **VRROOM Network Stability & Auto-Watchdog:** Enabled OS-level `SO_KEEPALIVE` + `TCP_NODELAY` on port `2222` to prevent half-open sockets from exhausting VRROOM's lwIP socket table, switched routine polls to lightweight 60s heartbeats (reducing daily TCP traffic by 85%), and added HTTP CGI soft-reboot recovery (`Soft-Reboot VRROOM`).
- **1-Click V4L2 USB Grabber Reset:** Added `Reset USB Grabber` in Nonlinear Color Training to immediately clear `YUYV` thermal byte-slip (green/purple tint) without rebooting the Pi.

## 1.9.1 (2026-12-06)
- Upgraded **`vrroom-family-card.js` (v2)** for mobile/iPhone screens:
  - Fixed CSS Grid horizontal blowout (`min-width: 0`) that previously stretched the card and Shield Remote beyond mobile screen bounds.
  - Added an **Auto / Vertical Top-to-Bottom Signal Flow Infogram** (`ResizeObserver` switches automatically to portrait top-to-bottom flow below `680px` width, or lockable to `vertical` / `horizontal`).
  - Constrained the Shield Remote shell to an ergonomic handheld `332px` max-width centered on screen and prevented iOS Safari input auto-zoom.
  - Added **Visual Card Editor** (`VRROOMFamilyCardEditor`) so **Show visual editor** works natively on iOS & Desktop—with master `show_apps` toggle, per-app enable/disable checkboxes, custom names/icons/colors/package IDs, Shield app presets dropdown, and add/delete controls.

## 1.9.0 (2026-12-06)
- Added **`vrroom-family-card.js` Custom Home Assistant Dashboard Card**: a kid/family-friendly Lovelace card combining 1-tap source switcher tiles, the live 60fps animated VRROOM signal flow infogram, and a VRROOM-themed NVIDIA Shield remote (D-Pad with hold-to-scroll & long-press OK, streaming app quick-launchers, and keyboard search).
- Automatically copies `vrroom-family-card.js` into Home Assistant's `/config/www/` (`/local/vrroom-family-card.js`) on add-on startup and adds MQTT Discovery sensors for `insel`, `mutetx0audio`, and `mutetx1audio` for instant dashboard sync.

## 1.8.0 (2026-12-05)
- Fixed **5-Bar Test Pattern** uniform-brightness bug: HyperHDR's `color` endpoint only reads a single RGB triplet `[R,G,B]` and fills all LEDs uniformly; restored a strict schema-compliant `320x180` 5-column PNG via `"command": "image"` (removing the non-schema `"origin"` and negative `"duration"` keys that HyperHDR previously rejected) with 6px black separator gaps so all 5 descending brightness bars render cleanly across top & bottom strips.
- Updated topology, presets, and defaults for the **Family-Proof HDMI 1 Layout** (`VRROOM TX0 → LG C4 HDMI 1`, `LG C4 HDMI 2 → Soundbar eARC`, `VRROOM TX1 → HyperHDR`, `VRROOM HDMI Audio → Soundbar HDMI 1`), defaulting `auto_earc_guard` to `false` so LG C4 eARC & SIMPLINK stay ON 24/7.

## 1.7.1 (2026-12-05)
- Fixed **5-Bar Test Pattern** streaming by driving HyperHDR's native per-LED RGB `color` buffer across the exact WS2812 pixel count instead of PNG `image` schema payloads.
- Added glowing red **`■ Stop Test Frames`** buttons right next to **Stream 5-Bar Test**, **Send Swatch**, and the top toolbar (plus **`Esc` keyboard shortcut**): immediately cancels pending drag timers, clears both `priority: 10` and `priority: -1` (`clearall`) in HyperHDR, and re-enables `VIDEOGRABBER` so test frames never stick.
- Added automatic **5-Bar Perceptual Reference Columns** (`100% / 75% / 50% / 25% / 0%`) to both the Pop-Out Chrome Cast reference tab and the rooted LG C4 SSH swatch view.

## 1.7.0 (2026-12-04)
- Renamed color calibration module to `led_tuner.py` (**Nonlinear Color Training**) and moved it into a dedicated top-level navigation tab styled in VRROOM Studio's native deep-navy & cyan theme.
- Added **Automatic LG C4 Power-On Re-Lockdown** (detects TV wake transitions & webOS setting drift after power cycles; defaults idle auto-restore to OFF so Shield home-screen/pause never unlocks the TV).
- Added **Soundbar eARC Preservation** (`set cec on` + `set cecla 1` + `set archbr on` on VRROOM while LG C4 SIMPLINK stays OFF via SSH) and restored physical `eARC AUDIO OUT` + `HDMI AUDIO OUT` infogram labels.
- Added **Clean HDR10 Automix Preset** (`ediddvflag off`) to eliminate Shield 594MHz Dolby Vision audio cutouts when DV is disabled on VRROOM.
- Fixed **Auto-Swatch on C4** via localhost `/tmp` HTTP serving on the rooted TV and added a **Pop Out Swatch Tab** button for live Chrome Casting to Shield.
