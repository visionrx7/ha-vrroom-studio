# Changelog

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
