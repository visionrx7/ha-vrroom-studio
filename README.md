# VRROOM Studio — Home Assistant Add-on (App) Repository

[![Open your Home Assistant instance and show the add add-on repository dialog with a specific repository URL pre-filled.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fvisionrx7%2Fha-vrroom-studio)

A full-featured Home Assistant Add-on (App) for the **HDFury VRROOM (8K HDMI 2.1 Matrix)** delivering real-time sub-second telemetry, CTA-861 EDID validation & slot uploading, Dolby Vision / LLDV / HDR metadata control, MQTT Auto-Discovery entities, native Home Assistant Event Bus triggers, and a live Ingress Web UI & TCP console.

## Repository Structure

```text
ha-vrroom-studio/
├── .github/
│   └── workflows/
│       ├── builder.yaml        # Detects changes & triggers multi-arch BuildKit builds
│       ├── build-app.yaml      # Reusable Home Assistant Builder workflow (amd64 + aarch64)
│       └── lint.yaml           # Automated YAML & Python syntax verification
├── vrroom_studio/
│   ├── app/
│   │   ├── main.py             # Async FastAPI + TCP 2222 + HTTP CGI + MQTT Discovery engine
│   │   └── static/
│   │       └── index.html      # Responsive Ingress Web UI (Matrix, Telemetry, EDID, Console)
│   ├── translations/
│   │   └── en.yaml             # Configuration UI labels & descriptions
│   ├── CHANGELOG.md
│   ├── DOCS.md
│   ├── Dockerfile              # Multi-arch ghcr.io/home-assistant/base-python build
│   ├── config.yaml             # Add-on manifest (Ingress, MQTT service, Backup mount)
│   ├── icon.png
│   ├── logo.png
│   ├── requirements.txt
│   └── run.sh                  # S6-overlay v3 bashio entrypoint
├── LICENSE
├── README.md
└── repository.yaml             # Home Assistant repository metadata
```

## Quick Installation (GitHub Repository)

1. Push this repository to GitHub (e.g., `https://github.com/visionrx7/ha-vrroom-studio`).
2. Replace `YOUR_GITHUB_USERNAME` in `repository.yaml`, `README.md`, and `vrroom_studio/config.yaml` (`image:` field).
3. Push to `main` so GitHub Actions builds and publishes the multi-arch container image to `ghcr.io`.
   - **Important:** After the first workflow run, open your GitHub **Package Settings** for `vrroom-studio` and change visibility from **Private** to **Public** so Home Assistant Supervisor can pull it without credentials.
4. In Home Assistant, navigate to **Settings → Apps (Add-ons) → Install App (Add-on Store) → ⋮ (Top Right) → Repositories** and add your GitHub repository URL.
5. Install **VRROOM Studio**, enter your VRROOM's IP address in the **Configuration** tab, and start the app.

## Local Development Installation (No GitHub Required)

To build directly on your Home Assistant OS / Supervised host without GHCR:
1. Extract `vrroom-studio-local-addon.zip` into `/addons/vrroom_studio` (or `/local_apps/vrroom_studio` on newer HA OS installations via Samba/SSH).
2. In Home Assistant, go to the App/Add-on Store → **⋮ → Check for updates**, then install **VRROOM Studio** under **Local Apps / Local Add-ons**.
