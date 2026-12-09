/**
 * VRROOM Family Theater & Shield Remote Card (v2.0 / VRROOM Studio v1.9.1)
 * Mobile-Responsive Edition with:
 *  - Auto / Vertical Top-to-Bottom Signal Flow Infogram for iPhone & narrow columns (zero horizontal overflow!)
 *  - Ergonomic thumb-sized NVIDIA Shield Remote (locked max-width so it never stretches wide)
 *  - Editable & Disableable Quick-Launch App Buttons (master toggle + per-app enable/edit/add/remove)
 *  - Full Home Assistant Visual Card Editor ("Show visual editor" enabled on iOS & Desktop!)
 */

const DEFAULT_APPS = [
  { name: "YouTube", enabled: true, color: "#ef4444", activity: "https://www.youtube.com", icon: "▶" },
  { name: "Disney+", enabled: true, color: "#38bdf8", activity: "com.disney.disneyplus", icon: "✦" },
  { name: "Netflix", enabled: true, color: "#dc2626", activity: "com.netflix.ninja", icon: "N" },
  { name: "Plex", enabled: true, color: "#f59e0b", activity: "com.plexapp.android", icon: "◈" },
  { name: "Prime", enabled: true, color: "#0ea5e9", activity: "com.amazon.amazonvideo.livingroom", icon: "P" },
  { name: "Moonlight", enabled: true, color: "#a855f7", activity: "com.limelight", icon: "☾" }
];

const APP_PRESETS = [
  { label: "Select a Shield App Preset...", name: "", activity: "", icon: "", color: "" },
  { label: "YouTube (Official)", name: "YouTube", activity: "https://www.youtube.com", icon: "▶", color: "#ef4444" },
  { label: "SmartTube (Ad-Free YT)", name: "SmartTube", activity: "com.teamsmart.videomanager.tv", icon: "▶", color: "#ef4444" },
  { label: "Disney+", name: "Disney+", activity: "com.disney.disneyplus", icon: "✦", color: "#38bdf8" },
  { label: "Netflix", name: "Netflix", activity: "com.netflix.ninja", icon: "N", color: "#dc2626" },
  { label: "Plex", name: "Plex", activity: "com.plexapp.android", icon: "◈", color: "#f59e0b" },
  { label: "Jellyfin", name: "Jellyfin", activity: "org.jellyfin.androidtv", icon: "◉", color: "#a855f7" },
  { label: "Kodi", name: "Kodi", activity: "org.xbmc.kodi", icon: "⬡", color: "#0ea5e9" },
  { label: "Prime Video", name: "Prime", activity: "com.amazon.amazonvideo.livingroom", icon: "P", color: "#0ea5e9" },
  { label: "Max (HBO)", name: "Max", activity: "com.wbd.stream", icon: "M", color: "#6366f1" },
  { label: "Hulu", name: "Hulu", activity: "com.hulu.livingroomplus", icon: "H", color: "#22c55e" },
  { label: "PBS KIDS Video", name: "PBS Kids", activity: "org.pbskids.video", icon: "★", color: "#84cc16" },
  { label: "Apple TV+", name: "Apple TV", activity: "com.apple.atve.androidtv.appletv", icon: "", color: "#94a3b8" },
  { label: "Spotify", name: "Spotify", activity: "com.spotify.tv.android", icon: "♪", color: "#22c55e" },
  { label: "Twitch", name: "Twitch", activity: "tv.twitch.android.app", icon: "💬", color: "#a855f7" },
  { label: "Moonlight Game Stream", name: "Moonlight", activity: "com.limelight", icon: "☾", color: "#a855f7" }
];

const DEFAULT_SOURCES = [
  { index: "0", name: "Shield TV", sub: "Movies & Apps", icon: "📺", wake_shield: true },
  { index: "1", name: "PS4 Pro", sub: "PlayStation", icon: "🎮", wake_shield: false },
  { index: "2", name: "Batocera", sub: "Arcade", icon: "🕹️", wake_shield: false },
  { index: "3", name: "Retro", sub: "Classics", icon: "👾", wake_shield: false }
];

function cloneApps(apps) {
  return (apps || DEFAULT_APPS).map(a => ({
    name: a.name ?? "App",
    enabled: a.enabled !== false,
    color: a.color || "#38bdf8",
    activity: a.activity || "",
    icon: a.icon || "▶"
  }));
}

function cloneSources(sources) {
  return (sources || DEFAULT_SOURCES).map((s, idx) => ({
    index: String(s.index ?? idx),
    name: s.name ?? `HDMI ${idx}`,
    sub: s.sub ?? "",
    icon: s.icon ?? "🎬",
    wake_shield: !!s.wake_shield
  }));
}

class VRROOMFamilyCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._config = {};
    this._rendered = false;
    this._wires = new Map();
    this._rafId = null;
    this._resizeObs = null;
    this._activeOrient = "vertical"; // "vertical" | "horizontal"
    this._holdTimer = null;
    this._holdInterval = null;
    this._lastSig = "";
  }

  static getConfigElement() {
    return document.createElement("vrroom-family-card-editor");
  }

  static getStubConfig() {
    return {
      title: "Family Theater",
      shield_entity: "",
      infogram_layout: "auto",
      remote_first_on_mobile: false,
      show_infogram: true,
      show_apps: true,
      show_search: true,
      apps: cloneApps(DEFAULT_APPS)
    };
  }

  setConfig(config) {
    this._config = {
      title: config.title || "Family Theater",
      shield_entity: config.shield_entity || "",
      volume_entity: config.volume_entity || "",
      tv_media_entity: config.tv_media_entity || "",
      tv_hdmi_source: config.tv_hdmi_source || "",
      infogram_layout: config.infogram_layout || "auto", // "auto" | "vertical" | "horizontal"
      remote_first_on_mobile: !!config.remote_first_on_mobile,
      show_infogram: config.show_infogram !== false,
      show_apps: config.show_apps !== false,
      show_search: config.show_search !== false,
      sources: cloneSources(config.sources),
      apps: cloneApps(config.apps),
      ...config
    };
    this._config.apps = cloneApps(config.apps);
    this._config.sources = cloneSources(config.sources);
    this._lastSig = "";
    this._rendered = false;
    this._render();
    this._updateStates();
  }

  connectedCallback() {
    if (!this._rendered && this._config) {
      this._render();
    }
    if (!this._resizeObs && typeof ResizeObserver !== "undefined") {
      this._resizeObs = new ResizeObserver((entries) => {
        for (const entry of entries) {
          const w = entry.contentRect.width;
          if (w > 0) this._checkResponsiveOrientation(w);
        }
      });
      this._resizeObs.observe(this);
    }
    this._startAnimation();
  }

  disconnectedCallback() {
    if (this._rafId) {
      cancelAnimationFrame(this._rafId);
      this._rafId = null;
    }
    if (this._resizeObs) {
      this._resizeObs.disconnect();
      this._resizeObs = null;
    }
  }

  _computeDesiredOrient(widthPx) {
    const mode = this._config.infogram_layout || "auto";
    if (mode === "vertical") return "vertical";
    if (mode === "horizontal") return "horizontal";
    const w = widthPx || this.getBoundingClientRect().width || window.innerWidth || 390;
    return w < 680 ? "vertical" : "horizontal";
  }

  _checkResponsiveOrientation(widthPx) {
    if (!this._config.show_infogram) return;
    const nextOrient = this._computeDesiredOrient(widthPx);
    if (nextOrient !== this._activeOrient) {
      this._activeOrient = nextOrient;
      this._lastSig = "";
      this._render();
      this._updateStates();
    }
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._rendered) {
      this._render();
    }
    this._updateStates();
  }

  _findEntity(domain, keywords) {
    if (!this._hass || !this._hass.states) return "";
    const keys = Object.keys(this._hass.states).filter(k => k.startsWith(domain + "."));
    for (const kw of keywords) {
      const hit = keys.find(k => k.toLowerCase().includes(kw));
      if (hit) return hit;
    }
    return "";
  }

  _getShieldEntity() {
    if (this._config.shield_entity) return this._config.shield_entity;
    return this._findEntity("remote", ["shield", "nvidia", "android", "living", "theater", "tv"]);
  }

  _readVrroomState() {
    const s = (this._hass && this._hass.states) ? this._hass.states : {};
    const val = (eid) => (eid && s[eid] && s[eid].state && s[eid].state !== "unknown" && s[eid].state !== "unavailable") ? s[eid].state : "";

    const rx0Ent = this._config.rx0_entity || this._findEntity("sensor", ["rx0_input_signal", "vrroom_rx0"]);
    const tx0Ent = this._config.tx0_entity || this._findEntity("sensor", ["tx0_output_signal", "vrroom_tx0"]);
    const tx1Ent = this._config.tx1_entity || this._findEntity("sensor", ["tx1_output_signal", "vrroom_tx1"]);
    const aud0Ent = this._config.aud0_entity || this._findEntity("sensor", ["hdmi_input_audio_stream", "vrroom_aud0"]);
    const audOutEnt = this._config.audout_entity || this._findEntity("sensor", ["earc_audio_out_stream", "vrroom_audout"]);
    const inselEnt = this._config.insel_entity || this._findEntity("sensor", ["vrroom_insel", "input_routing"]);
    const selTx0Ent = this._config.select_tx0_entity || this._findEntity("select", ["tx0_source_input", "vrroom_tx0"]);
    const opEnt = this._config.opmode_entity || this._findEntity("sensor", ["operation_mode", "vrroom_opmode"]);
    const mute0Ent = this._config.mutetx0_entity || this._findEntity("sensor", ["vrroom_mutetx0audio"]);
    const mute1Ent = this._config.mutetx1_entity || this._findEntity("sensor", ["vrroom_mutetx1audio"]);

    let tx0In = "0", tx1In = "4";
    const inselRaw = val(inselEnt);
    if (inselRaw) {
      const nums = inselRaw.match(/\d+/g) || ["0", "4"];
      tx0In = nums[0] || "0";
      tx1In = nums[1] || "4";
    } else if (selTx0Ent && s[selTx0Ent]) {
      const m = String(s[selTx0Ent].state || "0").match(/^(\d)/);
      if (m) tx0In = m[1];
    }

    return {
      selTx0Ent,
      selectOptions: (selTx0Ent && s[selTx0Ent]?.attributes?.options) || [],
      rx0: val(rx0Ent),
      tx0: val(tx0Ent),
      tx1: val(tx1Ent),
      aud0: val(aud0Ent),
      audout: val(audOutEnt),
      opmode: val(opEnt) || "0",
      tx0In,
      tx1In,
      hasMuteSensor: !!(val(mute0Ent) || val(mute1Ent)),
      rawMute0: val(mute0Ent).toLowerCase().includes("on"),
      rawMute1: val(mute1Ent).toLowerCase().includes("on")
    };
  }

  _haptic() {
    try { if (navigator.vibrate) navigator.vibrate(12); } catch (_) {}
  }

  _selectSource(srcObj) {
    if (!this._hass) return;
    this._haptic();
    const vr = this._readVrroomState();
    const idx = String(srcObj.index);

    if (vr.selTx0Ent && vr.selectOptions.length) {
      const matchOpt = vr.selectOptions.find(o => String(o).startsWith(idx + ":"));
      if (matchOpt) {
        this._hass.callService("select", "select_option", {
          entity_id: vr.selTx0Ent,
          option: matchOpt
        });
      }
    } else if (this._hass.services?.mqtt?.publish) {
      this._hass.callService("mqtt", "publish", {
        topic: "vrroom_studio/cmd/raw",
        payload: `set inseltx0 ${idx}`
      });
    }

    if (srcObj.wake_shield) {
      const shieldEnt = this._getShieldEntity();
      if (shieldEnt) {
        this._hass.callService("remote", "turn_on", { entity_id: shieldEnt });
      }
    }

    if (this._config.tv_media_entity && this._config.tv_hdmi_source) {
      this._hass.callService("media_player", "select_source", {
        entity_id: this._config.tv_media_entity,
        source: this._config.tv_hdmi_source
      });
    }
  }

  _sendShieldKey(command, holdSecs = 0) {
    if (!this._hass) return;
    this._haptic();

    if (this._config.volume_entity && ["VOLUME_UP", "VOLUME_DOWN", "VOLUME_MUTE"].includes(command)) {
      const ve = this._config.volume_entity;
      if (command === "VOLUME_UP") {
        this._hass.callService("media_player", "volume_up", { entity_id: ve });
        return;
      } else if (command === "VOLUME_DOWN") {
        this._hass.callService("media_player", "volume_down", { entity_id: ve });
        return;
      } else if (command === "VOLUME_MUTE") {
        const curMute = !!this._hass.states[ve]?.attributes?.is_volume_muted;
        this._hass.callService("media_player", "volume_mute", { entity_id: ve, is_volume_muted: !curMute });
        return;
      }
    }

    const shieldEnt = this._getShieldEntity();
    if (!shieldEnt) return;
    const data = { entity_id: shieldEnt, command };
    if (holdSecs > 0) data.hold_secs = holdSecs;
    this._hass.callService("remote", "send_command", data);
  }

  _toggleShieldPower() {
    if (!this._hass) return;
    this._haptic();
    const shieldEnt = this._getShieldEntity();
    if (!shieldEnt) return;
    const st = this._hass.states[shieldEnt]?.state;
    this._hass.callService("remote", st === "on" ? "turn_off" : "turn_on", { entity_id: shieldEnt });
  }

  _launchApp(activity) {
    if (!this._hass || !activity) return;
    this._haptic();
    const shieldEnt = this._getShieldEntity();
    if (!shieldEnt) return;
    this._hass.callService("remote", "turn_on", {
      entity_id: shieldEnt,
      activity
    });
  }

  _sendSearchText() {
    const inp = this.shadowRoot.getElementById("shieldSearchInput");
    if (!inp || !inp.value.trim()) return;
    const shieldEnt = this._getShieldEntity();
    if (!shieldEnt || !this._hass) return;
    this._haptic();
    this._hass.callService("remote", "send_command", {
      entity_id: shieldEnt,
      command: `text:${inp.value.trim()}`
    });
    inp.value = "";
  }

  _buildVerticalSvg(sources) {
    // True Portrait / Mobile Top-to-Bottom Signal Flow SVG (viewBox 0 0 380 404 — zero horizontal overflow!)
    const inXs = [10, 102, 194, 286];
    const inCxs = [52, 144, 236, 328];
    return `
      <svg class="flow-svg vertical" viewBox="0 0 380 404" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <g id="famChevron">
            <polyline points="-4,-3.5 2,0 -4,3.5" fill="none" stroke="#ffffff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />
          </g>
        </defs>

        <!-- External Input Beds (Top y=64 -> Chassis Bulkhead Pins at y=126) -->
        <path id="bed-in0" class="wire-bed" d="M 52 64 C 52 98, 135 92, 135 126" />
        <path id="bed-in1" class="wire-bed" d="M 144 64 C 144 96, 135 96, 135 126" />
        <path id="bed-in2" class="wire-bed" d="M 236 64 C 236 96, 245 96, 245 126" />
        <path id="bed-in3" class="wire-bed" d="M 328 64 C 328 98, 245 92, 245 126" />

        <!-- Pre-Split Combined A+V Trunks (y=126 -> Split Hub at 190, 196) -->
        <path id="bed-core-trunk0"  class="wire-bed" d="M 135 126 C 135 168, 190 162, 190 196" />
        <path id="bed-core-xbar-up" class="wire-bed" d="M 245 126 C 245 168, 190 162, 190 196" style="opacity:0.3;" />

        <!-- Post-Split Branches inside Chassis (190, 196 -> Bottom Chassis Edge y=262) -->
        <path id="bed-core-tx0"   class="wire-bed" d="M 190 196 C 190 228, 67 226, 67 262" />
        <path id="bed-core-split" class="wire-bed" d="M 190 196 L 190 262" />
        <path id="bed-core-aud"   class="wire-bed" d="M 190 196 C 190 228, 313 226, 313 262" />

        <!-- External Output Wires (y=262 -> Output Sink Boxes at y=324) -->
        <path id="bed-tx0" class="wire-bed" d="M 67 262 L 67 324" />
        <path id="bed-tx1" class="wire-bed" d="M 190 262 L 190 324" />
        <path id="bed-aud" class="wire-bed" d="M 313 262 L 313 324" />

        <!-- Active Glowing Wires -->
        <path id="glow-in0" class="wire-glow av" d="M 52 64 C 52 98, 135 92, 135 126" />
        <path id="glow-in1" class="wire-glow av" d="M 144 64 C 144 96, 135 96, 135 126" />
        <path id="glow-in2" class="wire-glow av" d="M 236 64 C 236 96, 245 96, 245 126" />
        <path id="glow-in3" class="wire-glow av" d="M 328 64 C 328 98, 245 92, 245 126" />

        <path id="glow-core-trunk0"  class="wire-glow av" d="M 135 126 C 135 168, 190 162, 190 196" />
        <path id="glow-core-xbar-up" class="wire-glow av" d="M 245 126 C 245 168, 190 162, 190 196" />

        <path id="glow-core-tx0"   class="wire-glow vid" d="M 190 196 C 190 228, 67 226, 67 262" />
        <path id="glow-core-split" class="wire-glow vid" d="M 190 196 L 190 262" />
        <path id="glow-core-aud"   class="wire-glow aud" d="M 190 196 C 190 228, 313 226, 313 262" />

        <path id="glow-tx0" class="wire-glow vid" d="M 67 262 L 67 324" />
        <path id="glow-tx1" class="wire-glow vid" d="M 190 262 L 190 324" />
        <path id="glow-aud" class="wire-glow aud" d="M 313 262 L 313 324" />

        <g id="chevronLayer"></g>

        <!-- Top 4 Tappable Input Boxes -->
        ${[0, 1, 2, 3].map((i) => {
          const x = inXs[i];
          const cx = inCxs[i];
          const src = sources[i] || { index: String(i), name: "HDMI " + i };
          const shortTitle = src.name.length > 11 ? src.name.slice(0, 10) + "…" : src.name;
          return `
            <g class="in-group" data-svg-src="${src.index}">
              <rect id="box-in${i}" class="node-box" x="${x}" y="10" width="84" height="54" />
              <text class="node-title" x="${cx}" y="31" text-anchor="middle" style="font-size:10.5px;">${this._escape(shortTitle)}</text>
              <text class="node-sub" x="${cx}" y="49" text-anchor="middle" style="font-size:9px;" id="sub-in${i}">Tap</text>
            </g>
          `;
        }).join("")}

        <!-- Center VRROOM Chassis -->
        <rect x="24" y="126" width="332" height="136" rx="13" fill="rgba(15, 23, 42, 0.76)" stroke="#38bdf8" stroke-width="1.6" stroke-dasharray="5,3" />
        <text x="190" y="146" text-anchor="middle" fill="#38bdf8" font-size="11" font-weight="800" letter-spacing="1.1">VRROOM 4K HDMI 2.1</text>

        <circle id="portPin0" cx="135" cy="126" r="4" fill="#334155" stroke="#0b1222" stroke-width="1.5" />
        <circle id="portPin1" cx="245" cy="126" r="4" fill="#334155" stroke="#0b1222" stroke-width="1.5" />
        <circle id="splitHub0" cx="190" cy="196" r="7" fill="#334155" stroke="#1e293b" stroke-width="1.8" />

        <!-- Bottom 3 Output Destination Boxes -->
        <g>
          <rect id="box-tx0" class="node-box" x="10" y="324" width="114" height="68" />
          <text class="node-title" x="67" y="344" text-anchor="middle" style="font-size:10.8px;">LG C4 OLED TV</text>
          <text class="node-sub" x="67" y="362" text-anchor="middle" style="font-size:9.2px;" id="sub-tx0">Standby</text>
          <text class="node-badge" x="67" y="380" text-anchor="middle" fill="#06b6d4">HDMI 1 VIDEO</text>
        </g>
        <g>
          <rect id="box-tx1" class="node-box" x="133" y="324" width="114" height="68" />
          <text class="node-title" x="190" y="344" text-anchor="middle" style="font-size:10.8px;">AMBILIGHT</text>
          <text class="node-sub" x="190" y="362" text-anchor="middle" style="font-size:9.2px;" id="sub-tx1">Standby</text>
          <text class="node-badge" x="190" y="380" text-anchor="middle" fill="#06b6d4">HYPERHDR</text>
        </g>
        <g>
          <rect id="box-aud" class="node-box" x="256" y="324" width="114" height="68" />
          <text class="node-title" x="313" y="344" text-anchor="middle" style="font-size:10.8px;">SOUNDBAR</text>
          <text class="node-sub" x="313" y="362" text-anchor="middle" style="font-size:9.2px;" id="sub-aud">Quiet</text>
          <text class="node-badge" x="313" y="380" text-anchor="middle" fill="#ef4444">SURROUND</text>
        </g>
      </svg>
    `;
  }

  _buildHorizontalSvg(sources) {
    return `
      <svg class="flow-svg horizontal" viewBox="0 0 1060 350" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <g id="famChevron">
            <polyline points="-5,-4 2,0 -5,4" fill="none" stroke="#ffffff" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" />
          </g>
        </defs>

        <path id="bed-in0" class="wire-bed" d="M 215 55 C 295 55, 315 145, 385 145" />
        <path id="bed-in1" class="wire-bed" d="M 215 132 C 295 132, 315 145, 385 145" />
        <path id="bed-in2" class="wire-bed" d="M 215 209 C 295 209, 315 205, 385 205" />
        <path id="bed-in3" class="wire-bed" d="M 215 286 C 295 286, 315 205, 385 205" />

        <path id="bed-core-trunk0"  class="wire-bed" d="M 385 145 L 515 145" />
        <path id="bed-core-trunk1"  class="wire-bed" d="M 385 205 L 515 205" />
        <path id="bed-core-xbar-up" class="wire-bed" d="M 385 205 C 445 205, 455 145, 515 145" style="opacity:0.22;" />
        <path id="bed-core-xbar-dn" class="wire-bed" d="M 385 145 C 445 145, 455 205, 515 205" style="opacity:0.22;" />

        <path id="bed-core-tx0"   class="wire-bed" d="M 515 145 C 565 145, 585 68, 675 68" />
        <path id="bed-core-split" class="wire-bed" d="M 515 145 C 565 145, 585 150, 675 150" />
        <path id="bed-core-mat1"  class="wire-bed" d="M 515 205 C 565 205, 585 150, 675 150" />
        <path id="bed-core-earc"  class="wire-bed" d="M 515 145 C 560 145, 585 232, 675 232" />
        <path id="bed-core-aud"   class="wire-bed" d="M 515 145 C 555 145, 585 305, 675 305" />

        <path id="bed-tx0"  class="wire-bed" d="M 675 68 L 835 68" />
        <path id="bed-tx1"  class="wire-bed" d="M 675 150 L 835 150" />
        <path id="bed-earc" class="wire-bed" d="M 675 232 L 835 232" />
        <path id="bed-aud"  class="wire-bed" d="M 675 305 L 835 305" />

        <path id="glow-in0" class="wire-glow av" d="M 215 55 C 295 55, 315 145, 385 145" />
        <path id="glow-in1" class="wire-glow av" d="M 215 132 C 295 132, 315 145, 385 145" />
        <path id="glow-in2" class="wire-glow av" d="M 215 209 C 295 209, 315 205, 385 205" />
        <path id="glow-in3" class="wire-glow av" d="M 215 286 C 295 286, 315 205, 385 205" />

        <path id="glow-core-trunk0"  class="wire-glow av" d="M 385 145 L 515 145" />
        <path id="glow-core-trunk1"  class="wire-glow av" d="M 385 205 L 515 205" />
        <path id="glow-core-xbar-up" class="wire-glow av" d="M 385 205 C 445 205, 455 145, 515 145" />
        <path id="glow-core-xbar-dn" class="wire-glow av" d="M 385 145 C 445 145, 455 205, 515 205" />

        <path id="glow-core-tx0"   class="wire-glow vid" d="M 515 145 C 565 145, 585 68, 675 68" />
        <path id="glow-core-split" class="wire-glow vid" d="M 515 145 C 565 145, 585 150, 675 150" />
        <path id="glow-core-mat1"  class="wire-glow vid" d="M 515 205 C 565 205, 585 150, 675 150" />
        <path id="glow-core-earc"  class="wire-glow aud" d="M 515 145 C 560 145, 585 232, 675 232" />
        <path id="glow-core-aud"   class="wire-glow aud" d="M 515 145 C 555 145, 585 305, 675 305" />

        <path id="glow-tx0"  class="wire-glow vid" d="M 675 68 L 835 68" />
        <path id="glow-tx1"  class="wire-glow vid" d="M 675 150 L 835 150" />
        <path id="glow-earc" class="wire-glow aud" d="M 675 232 L 835 232" />
        <path id="glow-aud"  class="wire-glow aud" d="M 675 305 L 835 305" />

        <g id="chevronLayer"></g>

        ${[0, 1, 2, 3].map((i) => {
          const y = 26 + i * 77;
          const src = sources[i] || { index: String(i), name: "HDMI " + i };
          return `
            <g class="in-group" data-svg-src="${src.index}">
              <rect id="box-in${i}" class="node-box" x="18" y="${y}" width="197" height="58" />
              <text class="node-title" x="30" y="${y + 21}" id="lbl-in${i}">${this._escape(src.name)}</text>
              <text class="node-sub" x="30" y="${y + 40}" id="sub-in${i}">Tap to watch</text>
            </g>
          `;
        }).join("")}

        <rect x="385" y="40" width="290" height="275" rx="14" fill="rgba(15, 23, 42, 0.75)" stroke="#38bdf8" stroke-width="1.8" stroke-dasharray="5,3" />
        <text x="530" y="65" text-anchor="middle" fill="#38bdf8" font-size="13" font-weight="800" letter-spacing="1.2">VRROOM HOME THEATER</text>
        <text x="530" y="84" text-anchor="middle" fill="#94a3b8" font-size="10.5" font-family="monospace">4K HDR HDMI 2.1 Splitter</text>

        <circle id="portPin0" cx="385" cy="145" r="4.5" fill="#334155" stroke="#0b1222" stroke-width="1.5" />
        <circle id="portPin1" cx="385" cy="205" r="4.5" fill="#334155" stroke="#0b1222" stroke-width="1.5" />
        <circle id="splitHub0" cx="515" cy="145" r="7.5" fill="#334155" stroke="#1e293b" stroke-width="1.8" />
        <circle id="splitHub1" cx="515" cy="205" r="6.5" fill="#334155" stroke="#0f172a" stroke-width="1.5" />

        <g>
          <rect id="box-tx0" class="node-box" x="835" y="36" width="208" height="64" />
          <text class="node-title" x="847" y="56">LG C4 OLED TV (HDMI 1)</text>
          <text class="node-sub" x="847" y="74" id="sub-tx0">Standby</text>
          <text class="node-badge" x="847" y="90" fill="#06b6d4">MAIN PICTURE</text>
        </g>
        <g>
          <rect id="box-tx1" class="node-box" x="835" y="118" width="208" height="64" />
          <text class="node-title" x="847" y="138">AMBILIGHT LEDS (TX1)</text>
          <text class="node-sub" x="847" y="156" id="sub-tx1">Standby</text>
          <text class="node-badge" x="847" y="172" fill="#06b6d4">HYPERHDR GLOW</text>
        </g>
        <g>
          <rect id="box-earc" class="node-box" x="835" y="200" width="208" height="60" />
          <text class="node-title" x="847" y="220">TV APPS AUDIO (C4 eARC)</text>
          <text class="node-sub" x="847" y="238">C4 HDMI 2 → Soundbar</text>
          <text class="node-badge" x="847" y="252" fill="#94a3b8">DIRECT TV LINK</text>
        </g>
        <g>
          <rect id="box-aud" class="node-box" x="835" y="273" width="208" height="60" />
          <text class="node-title" x="847" y="293">SOUNDBAR (HDMI 1 IN)</text>
          <text class="node-sub" x="847" y="311" id="sub-aud">Standby</text>
          <text class="node-badge" x="847" y="325" fill="#ef4444">SURROUND SOUND</text>
        </g>
      </svg>
    `;
  }

  _render() {
    this._activeOrient = this._computeDesiredOrient();
    const isVert = this._activeOrient === "vertical";
    const sources = this._config.sources || DEFAULT_SOURCES;
    const enabledApps = (this._config.apps || DEFAULT_APPS).filter(a => a.enabled !== false && a.name);
    const showAppsSection = this._config.show_apps !== false && enabledApps.length > 0;

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          --bg: #080d1a;
          --panel: #11192c;
          --panel-alt: #18233c;
          --panel-deep: #0b1222;
          --border: #253556;
          --text: #e2e8f0;
          --muted: #94a3b8;
          --accent: #38bdf8;
          --av-magenta: #d946ef;
          --vid-cyan: #06b6d4;
          --aud-red: #ef4444;
          --ok: #22c55e;
          --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
          display: block;
          width: 100%;
          max-width: 100%;
          box-sizing: border-box;
        }
        *, *::before, *::after {
          box-sizing: border-box;
        }
        ha-card {
          background: var(--bg);
          color: var(--text);
          border: 1px solid var(--border);
          border-radius: 18px;
          padding: 14px;
          width: 100%;
          max-width: 100%;
          overflow: hidden;
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
          box-shadow: 0 10px 30px rgba(0, 0, 0, 0.45);
        }
        .top-bar {
          display: flex;
          flex-wrap: wrap;
          justify-content: space-between;
          align-items: center;
          gap: 8px;
          margin-bottom: 12px;
        }
        .title-wrap {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: 8px;
          min-width: 0;
        }
        .title-wrap h2 {
          margin: 0;
          font-size: 1.12rem;
          font-weight: 800;
          color: #f8fafc;
        }
        .status-pill {
          display: inline-flex;
          align-items: center;
          gap: 6px;
          padding: 4px 10px;
          border-radius: 999px;
          font-size: 0.73rem;
          font-weight: 700;
          background: var(--panel);
          border: 1px solid var(--border);
          color: var(--muted);
          max-width: 100%;
        }
        .dot { width: 8px; height: 8px; border-radius: 50%; background: #64748b; flex-shrink: 0; }
        .dot.live { background: var(--ok); box-shadow: 0 0 8px var(--ok); }

        /* 1. COMPACT MOBILE-FRIENDLY SOURCE SWITCHER TILES */
        .source-grid {
          display: grid;
          grid-template-columns: repeat(4, minmax(0, 1fr));
          gap: 10px;
          margin-bottom: 14px;
        }
        @media (max-width: 680px) {
          .source-grid {
            grid-template-columns: repeat(2, minmax(0, 1fr));
            gap: 8px;
          }
        }
        .src-tile {
          background: var(--panel);
          border: 1.8px solid var(--border);
          border-radius: 13px;
          padding: 10px;
          display: flex;
          align-items: center;
          gap: 9px;
          cursor: pointer;
          text-align: left;
          color: var(--text);
          min-width: 0;
          transition: transform 0.1s ease, border-color 0.2s ease, background 0.2s ease;
          user-select: none;
          touch-action: manipulation;
        }
        .src-tile:hover { border-color: var(--accent); background: var(--panel-alt); }
        .src-tile:active { transform: scale(0.96); }
        .src-tile.active {
          background: linear-gradient(135deg, rgba(217, 70, 239, 0.22), rgba(56, 189, 248, 0.14));
          border-color: var(--av-magenta);
          box-shadow: 0 0 14px rgba(217, 70, 239, 0.28);
        }
        .src-icon { font-size: 1.45rem; line-height: 1; flex-shrink: 0; }
        .src-txt { min-width: 0; overflow: hidden; }
        .src-name { font-size: 0.88rem; font-weight: 800; color: #fff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .src-sub { font-size: 0.69rem; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

        /* MAIN WORKSPACE GRID — min-width: 0 prevents ANY child overflow on mobile! */
        .theater-body {
          display: grid;
          grid-template-columns: minmax(0, 1fr) 328px;
          gap: 14px;
          align-items: start;
          width: 100%;
        }
        .theater-body.stacked,
        .theater-body.remote-only {
          grid-template-columns: minmax(0, 1fr);
        }
        @media (max-width: 960px) {
          .theater-body {
            grid-template-columns: minmax(0, 1fr);
          }
          .theater-body.mobile-remote-first .remote-shell {
            order: -1;
          }
        }

        /* 2. SIGNAL FLOW INFOGRAM */
        .infogram-card {
          background: var(--panel);
          border: 1px solid var(--border);
          border-radius: 16px;
          padding: 12px;
          min-width: 0;
          width: 100%;
        }
        .card-head {
          display: flex;
          flex-wrap: wrap;
          justify-content: space-between;
          align-items: center;
          gap: 6px;
          margin-bottom: 8px;
        }
        .card-head h3 {
          margin: 0;
          font-size: 0.78rem;
          text-transform: uppercase;
          letter-spacing: 0.06em;
          color: var(--accent);
        }
        .legend {
          display: flex;
          gap: 10px;
          font-size: 0.69rem;
          color: var(--muted);
          flex-wrap: wrap;
        }
        .leg { display: inline-flex; align-items: center; gap: 4px; font-weight: 600; }
        .sw { width: 14px; height: 6px; border-radius: 3px; display: inline-block; }
        .sw.av { background: var(--av-magenta); }
        .sw.vid { background: var(--vid-cyan); }
        .sw.aud { background: var(--aud-red); }

        .svg-box {
          background: radial-gradient(circle at 50% 50%, #131f3a 0%, #090f1d 100%);
          border: 1px solid var(--border);
          border-radius: 12px;
          padding: 6px;
          width: 100%;
          max-width: 100%;
          overflow-x: auto;
        }
        svg.flow-svg {
          width: 100%;
          height: auto;
          display: block;
          user-select: none;
        }
        svg.flow-svg.horizontal { min-width: 640px; }
        svg.flow-svg.vertical { min-width: 0; max-width: 420px; margin: 0 auto; }

        .wire-bed { fill: none; stroke: #1e293b; stroke-width: 7.5; stroke-linecap: round; opacity: 0.55; }
        .wire-glow { fill: none; stroke-width: 8.5; stroke-linecap: round; opacity: 0; transition: opacity 0.3s ease; }
        .wire-glow.active { opacity: 0.9; }
        .wire-glow.av { stroke: var(--av-magenta); filter: drop-shadow(0 0 5px rgba(217,70,239,0.75)); }
        .wire-glow.vid { stroke: var(--vid-cyan); filter: drop-shadow(0 0 5px rgba(6,182,212,0.75)); }
        .wire-glow.aud { stroke: var(--aud-red); filter: drop-shadow(0 0 5px rgba(239,68,68,0.75)); }

        .node-box { fill: #131d35; stroke: #2c3f66; stroke-width: 1.6; rx: 9; transition: all 0.25s ease; }
        .in-group { cursor: pointer; }
        .in-group:hover .node-box { stroke: var(--accent); fill: #192747; }
        .node-box.active-av { stroke: var(--av-magenta); stroke-width: 2.2; fill: #231438; }
        .node-box.active-vid { stroke: var(--vid-cyan); stroke-width: 2.2; fill: #0e293c; }
        .node-box.active-aud { stroke: var(--aud-red); stroke-width: 2.2; fill: #2d1420; }
        .node-title { fill: #f8fafc; font-size: 12px; font-weight: 700; }
        .node-sub { fill: #94a3b8; font-size: 10.5px; font-family: var(--mono); }
        .node-badge { font-size: 9px; font-weight: 700; font-family: var(--mono); }

        .now-playing-bar {
          display: grid;
          grid-template-columns: repeat(3, minmax(0, 1fr));
          gap: 8px;
          margin-top: 10px;
        }
        @media (max-width: 480px) {
          .now-playing-bar { grid-template-columns: minmax(0, 1fr); gap: 6px; }
          .np-chip { display: flex; justify-content: space-between; align-items: center; }
        }
        .np-chip {
          background: var(--panel-deep);
          border: 1px solid var(--border);
          border-radius: 9px;
          padding: 7px 10px;
          min-width: 0;
        }
        .np-lbl { font-size: 0.66rem; text-transform: uppercase; color: var(--muted); }
        .np-val { font-size: 0.78rem; font-family: var(--mono); color: #f1f5f9; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

        /* 3. ERGONOMIC THUMB-SIZED SHIELD REMOTE (NEVER OVER-WIDENS ON MOBILE!) */
        .remote-shell {
          width: 100%;
          max-width: 332px;
          margin: 0 auto;
          background: linear-gradient(180deg, #131d34 0%, #0b1222 100%);
          border: 1.5px solid #2b3f66;
          border-radius: 26px;
          padding: 16px 14px;
          display: flex;
          flex-direction: column;
          align-items: center;
          gap: 12px;
          box-shadow: inset 0 1px 0 rgba(255,255,255,0.06), 0 8px 24px rgba(0,0,0,0.4);
        }
        .remote-top {
          width: 100%;
          display: flex;
          justify-content: space-between;
          align-items: center;
        }
        .shield-badge {
          font-size: 0.75rem;
          font-weight: 800;
          letter-spacing: 0.08em;
          text-transform: uppercase;
          color: var(--accent);
          display: flex;
          align-items: center;
          gap: 6px;
        }
        .pwr-btn {
          width: 38px;
          height: 38px;
          border-radius: 50%;
          border: 1.5px solid #334155;
          background: #18233c;
          color: #f8fafc;
          font-size: 1rem;
          cursor: pointer;
          display: flex;
          align-items: center;
          justify-content: center;
          touch-action: manipulation;
          transition: all 0.15s ease;
        }
        .pwr-btn.on {
          border-color: var(--ok);
          color: var(--ok);
          box-shadow: 0 0 12px rgba(34, 197, 94, 0.35);
        }
        .pwr-btn:active { transform: scale(0.92); }

        .dpad-ring {
          position: relative;
          width: 176px;
          height: 176px;
          border-radius: 50%;
          background: radial-gradient(circle at 50% 50%, #1b2847 0%, #0f172a 100%);
          border: 2px solid #2c426b;
          box-shadow: 0 0 20px rgba(56, 189, 248, 0.12), inset 0 2px 6px rgba(255,255,255,0.05);
          display: flex;
          align-items: center;
          justify-content: center;
          user-select: none;
          touch-action: none;
        }
        .dpad-btn {
          position: absolute;
          width: 52px;
          height: 52px;
          border: none;
          background: transparent;
          color: #cbd5e1;
          font-size: 1.15rem;
          cursor: pointer;
          border-radius: 50%;
          display: flex;
          align-items: center;
          justify-content: center;
        }
        .dpad-btn:active { transform: scale(0.9); background: rgba(56, 189, 248, 0.25); color: #fff; }
        .dpad-up    { top: 4px; left: 62px; }
        .dpad-down  { bottom: 4px; left: 62px; }
        .dpad-left  { left: 4px; top: 62px; }
        .dpad-right { right: 4px; top: 62px; }

        .dpad-ok {
          width: 68px;
          height: 68px;
          border-radius: 50%;
          background: linear-gradient(145deg, #1e2f52, #131f38);
          border: 2px solid var(--accent);
          color: #f8fafc;
          font-weight: 800;
          font-size: 0.86rem;
          letter-spacing: 0.05em;
          cursor: pointer;
          box-shadow: 0 0 14px rgba(56, 189, 248, 0.28);
        }
        .dpad-ok:active { transform: scale(0.92); border-color: var(--av-magenta); }

        .remote-row {
          width: 100%;
          display: grid;
          grid-template-columns: repeat(3, minmax(0, 1fr));
          gap: 8px;
        }
        .r-btn {
          background: var(--panel-alt);
          border: 1px solid var(--border);
          border-radius: 12px;
          color: var(--text);
          padding: 9px 4px;
          font-size: 0.78rem;
          font-weight: 700;
          cursor: pointer;
          display: flex;
          flex-direction: column;
          align-items: center;
          justify-content: center;
          gap: 2px;
          user-select: none;
          touch-action: manipulation;
        }
        .r-btn span.ico { font-size: 1rem; line-height: 1.1; }
        .r-btn span.txt { font-size: 0.65rem; color: var(--muted); font-weight: 600; }
        .r-btn:active { transform: scale(0.94); background: rgba(56, 189, 248, 0.22); border-color: var(--accent); }

        .app-grid {
          width: 100%;
          display: grid;
          grid-template-columns: repeat(3, minmax(0, 1fr));
          gap: 7px;
          padding-top: 8px;
          border-top: 1px solid var(--border);
        }
        .app-pill {
          background: #10182b;
          border: 1px solid var(--border);
          border-radius: 10px;
          padding: 8px 5px;
          color: #f1f5f9;
          font-size: 0.73rem;
          font-weight: 700;
          cursor: pointer;
          display: flex;
          align-items: center;
          justify-content: center;
          gap: 4px;
          min-width: 0;
          touch-action: manipulation;
        }
        .app-pill span.aname { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
        .app-pill:active { transform: scale(0.94); border-color: var(--accent); }

        .search-bar {
          width: 100%;
          display: flex;
          gap: 6px;
        }
        .search-bar input {
          flex: 1;
          min-width: 0;
          background: #090f1d;
          border: 1px solid var(--border);
          border-radius: 9px;
          padding: 7px 10px;
          color: var(--text);
          font-size: 16px; /* Prevents iOS Safari auto-zoom on focus! */
        }
        .search-bar button {
          background: var(--accent);
          color: #082f49;
          border: none;
          border-radius: 9px;
          padding: 7px 12px;
          font-size: 0.76rem;
          font-weight: 800;
          cursor: pointer;
        }
      </style>

      <ha-card>
        <div class="top-bar">
          <div class="title-wrap">
            <h2>${this._escape(this._config.title)}</h2>
            <span class="status-pill"><span id="vrDot" class="dot"></span><span id="vrNowText">Ready</span></span>
          </div>
          <span class="status-pill" id="shieldActivityPill">Shield: Standby</span>
        </div>

        <div class="source-grid" id="sourceGrid">
          ${sources.map(s => `
            <button class="src-tile" data-src-idx="${s.index}">
              <span class="src-icon">${s.icon || "🎬"}</span>
              <div class="src-txt">
                <div class="src-name">${this._escape(s.name)}</div>
                <div class="src-sub">${this._escape(s.sub || "")}</div>
              </div>
            </button>
          `).join("")}
        </div>

        <div class="theater-body ${!this._config.show_infogram ? "remote-only" : (isVert ? "stacked" : "")} ${this._config.remote_first_on_mobile ? "mobile-remote-first" : ""}">
          ${this._config.show_infogram ? `
          <div class="infogram-card">
            <div class="card-head">
              <h3>Live Signal Flow</h3>
              <div class="legend">
                <span class="leg"><span class="sw av"></span>A+V</span>
                <span class="leg"><span class="sw vid"></span>Video</span>
                <span class="leg"><span class="sw aud"></span>Sound</span>
              </div>
            </div>

            <div class="svg-box">
              ${isVert ? this._buildVerticalSvg(sources) : this._buildHorizontalSvg(sources)}
            </div>

            <div class="now-playing-bar">
              <div class="np-chip">
                <div class="np-lbl">Watching</div>
                <div class="np-val" id="npSource">—</div>
              </div>
              <div class="np-chip">
                <div class="np-lbl">Video</div>
                <div class="np-val" id="npVideo">Standby</div>
              </div>
              <div class="np-chip">
                <div class="np-lbl">Audio</div>
                <div class="np-val" id="npAudio">Standby</div>
              </div>
            </div>
          </div>
          ` : ""}

          <div class="remote-shell">
            <div class="remote-top">
              <div class="shield-badge">
                <span style="color:var(--av-magenta);">◆</span> SHIELD REMOTE
              </div>
              <button class="pwr-btn" id="btnShieldPower" title="Shield Power Toggle">⏻</button>
            </div>

            <div class="dpad-ring">
              <button class="dpad-btn dpad-up" data-dpad="DPAD_UP">▲</button>
              <button class="dpad-btn dpad-down" data-dpad="DPAD_DOWN">▼</button>
              <button class="dpad-btn dpad-left" data-dpad="DPAD_LEFT">◀</button>
              <button class="dpad-btn dpad-right" data-dpad="DPAD_RIGHT">▶</button>
              <button class="dpad-ok" id="btnDpadOk">OK</button>
            </div>

            <div class="remote-row">
              <button class="r-btn" data-key="BACK"><span class="ico">↩</span><span class="txt">Back</span></button>
              <button class="r-btn" data-key="HOME"><span class="ico">⌂</span><span class="txt">Home</span></button>
              <button class="r-btn" data-key="MENU"><span class="ico">☰</span><span class="txt">Menu</span></button>
            </div>

            <div class="remote-row">
              <button class="r-btn" data-key="MEDIA_REWIND"><span class="ico">⏪</span><span class="txt">Rew</span></button>
              <button class="r-btn" data-key="MEDIA_PLAY_PAUSE"><span class="ico">⏯</span><span class="txt">Play/Pause</span></button>
              <button class="r-btn" data-key="MEDIA_FAST_FORWARD"><span class="ico">⏩</span><span class="txt">FF</span></button>
            </div>

            <div class="remote-row">
              <button class="r-btn" data-key="VOLUME_DOWN"><span class="ico">🔉</span><span class="txt">Vol -</span></button>
              <button class="r-btn" data-key="VOLUME_MUTE"><span class="ico">🔇</span><span class="txt">Mute</span></button>
              <button class="r-btn" data-key="VOLUME_UP"><span class="ico">🔊</span><span class="txt">Vol +</span></button>
            </div>

            ${showAppsSection ? `
            <div class="app-grid">
              ${enabledApps.map((a, idx) => `
                <button class="app-pill" data-app-idx="${idx}" style="border-left: 3px solid ${a.color || '#38bdf8'};">
                  <span>${a.icon || "▶"}</span>
                  <span class="aname">${this._escape(a.name)}</span>
                </button>
              `).join("")}
            </div>
            ` : ""}

            ${this._config.show_search ? `
            <div class="search-bar">
              <input type="text" id="shieldSearchInput" placeholder="Search on Shield..." />
              <button id="btnShieldType">Send</button>
            </div>
            ` : ""}
          </div>
        </div>
      </ha-card>
    `;

    this._bindEvents(enabledApps);
    this._initParticles();
    this._rendered = true;
  }

  _bindEvents(enabledApps) {
    const root = this.shadowRoot;
    const sources = this._config.sources || DEFAULT_SOURCES;

    root.querySelectorAll("[data-src-idx]").forEach(btn => {
      btn.addEventListener("click", () => {
        const idx = btn.getAttribute("data-src-idx");
        const srcObj = sources.find(s => String(s.index) === String(idx)) || { index: idx };
        this._selectSource(srcObj);
      });
    });

    root.querySelectorAll("[data-svg-src]").forEach(grp => {
      grp.addEventListener("click", () => {
        const idx = grp.getAttribute("data-svg-src");
        const srcObj = sources.find(s => String(s.index) === String(idx)) || { index: idx };
        this._selectSource(srcObj);
      });
    });

    const pwrBtn = root.getElementById("btnShieldPower");
    if (pwrBtn) pwrBtn.addEventListener("click", () => this._toggleShieldPower());

    const stopHold = () => {
      clearTimeout(this._holdTimer);
      clearInterval(this._holdInterval);
    };
    root.querySelectorAll("[data-dpad]").forEach(btn => {
      const key = btn.getAttribute("data-dpad");
      const startHold = (ev) => {
        ev.preventDefault();
        stopHold();
        this._sendShieldKey(key);
        this._holdTimer = setTimeout(() => {
          this._holdInterval = setInterval(() => this._sendShieldKey(key), 160);
        }, 380);
      };
      btn.addEventListener("pointerdown", startHold);
      btn.addEventListener("pointerup", stopHold);
      btn.addEventListener("pointerleave", stopHold);
      btn.addEventListener("pointercancel", stopHold);
    });

    const okBtn = root.getElementById("btnDpadOk");
    if (okBtn) {
      let longFired = false;
      okBtn.addEventListener("pointerdown", (ev) => {
        ev.preventDefault();
        longFired = false;
        clearTimeout(this._holdTimer);
        this._holdTimer = setTimeout(() => {
          longFired = true;
          this._sendShieldKey("DPAD_CENTER", 0.6);
        }, 500);
      });
      const finishOk = () => {
        clearTimeout(this._holdTimer);
        if (!longFired) this._sendShieldKey("DPAD_CENTER");
        longFired = false;
      };
      okBtn.addEventListener("pointerup", finishOk);
      okBtn.addEventListener("pointercancel", () => clearTimeout(this._holdTimer));
    }

    root.querySelectorAll("[data-key]").forEach(btn => {
      btn.addEventListener("click", () => this._sendShieldKey(btn.getAttribute("data-key")));
    });

    root.querySelectorAll("[data-app-idx]").forEach(btn => {
      btn.addEventListener("click", () => {
        const app = enabledApps[parseInt(btn.getAttribute("data-app-idx"), 10)];
        if (app && app.activity) this._launchApp(app.activity);
      });
    });

    const typeBtn = root.getElementById("btnShieldType");
    const typeInp = root.getElementById("shieldSearchInput");
    if (typeBtn && typeInp) {
      typeBtn.addEventListener("click", () => this._sendSearchText());
      typeInp.addEventListener("keydown", (e) => {
        if (e.key === "Enter") this._sendSearchText();
      });
    }
  }

  _initParticles() {
    this._wires.clear();
    if (!this._config.show_infogram) return;
    const layer = this.shadowRoot.getElementById("chevronLayer");
    if (!layer) return;
    layer.innerHTML = "";
    const SVG_NS = "http://www.w3.org/2000/svg";
    const wireIds = [
      "in0", "in1", "in2", "in3",
      "core-trunk0", "core-trunk1", "core-xbar-up", "core-xbar-dn",
      "core-tx0", "core-split", "core-mat1", "core-earc", "core-aud",
      "tx0", "tx1", "earc", "aud"
    ];
    const spacing = this._activeOrient === "vertical" ? 38 : 52;
    wireIds.forEach(id => {
      const pathEl = this.shadowRoot.getElementById(`bed-${id}`);
      if (!pathEl) return;
      const len = pathEl.getTotalLength();
      const count = Math.max(2, Math.floor(len / spacing));
      const chevrons = [];
      for (let i = 0; i < count; i++) {
        const use = document.createElementNS(SVG_NS, "use");
        use.setAttribute("href", "#famChevron");
        use.style.display = "none";
        layer.appendChild(use);
        chevrons.push({ el: use, offset: (i / count) * len });
      }
      this._wires.set(id, { pathEl, len, chevrons, enabled: false });
    });
  }

  _startAnimation() {
    if (this._rafId) cancelAnimationFrame(this._rafId);
    let lastTs = performance.now();
    const tick = (now) => {
      const dt = Math.min(0.1, (now - lastTs) / 1000);
      lastTs = now;
      const speed = this._activeOrient === "vertical" ? 56 : 78;
      this._wires.forEach(w => {
        if (!w.enabled) return;
        w.chevrons.forEach(c => {
          c.offset = (c.offset + speed * dt) % w.len;
          const pt = w.pathEl.getPointAtLength(c.offset);
          const pt2 = w.pathEl.getPointAtLength(Math.min(w.len, c.offset + 2));
          const angle = Math.atan2(pt2.y - pt.y, pt2.x - pt.x) * (180 / Math.PI);
          c.el.setAttribute("transform", `translate(${pt.x.toFixed(1)},${pt.y.toFixed(1)}) rotate(${angle.toFixed(1)})`);
        });
      });
      this._rafId = requestAnimationFrame(tick);
    };
    this._rafId = requestAnimationFrame(tick);
  }

  _setWire(id, enabled, colorType = "av") {
    const glow = this.shadowRoot.getElementById(`glow-${id}`);
    const w = this._wires.get(id);
    if (glow) glow.className.baseVal = enabled ? `wire-glow active ${colorType}` : `wire-glow ${colorType}`;
    if (w) {
      w.enabled = enabled;
      w.chevrons.forEach(c => { c.el.style.display = enabled ? "inline" : "none"; });
    }
  }

  _isLive(str) {
    if (!str) return false;
    const s = String(str).toLowerCase().trim();
    if (!s || s === "—" || s === "-" || s === "off" || s === "0" || s === "unknown" || s === "unavailable") return false;
    if (s.includes("not connected") || s.includes("no signal") || s.startsWith("off ") || s.includes("0x0") || s.includes("no input routed")) return false;
    return true;
  }

  _short(str, maxLen = 24, fb = "Standby") {
    if (!str) return fb;
    return str.length > maxLen ? str.slice(0, maxLen - 1) + "…" : str;
  }

  _updateStates() {
    if (!this._hass || !this._rendered) return;
    const root = this.shadowRoot;
    const vr = this._readVrroomState();
    const shieldEnt = this._getShieldEntity();
    const shieldStateObj = shieldEnt ? this._hass.states[shieldEnt] : null;
    const shieldOn = shieldStateObj?.state === "on";
    const curActivity = shieldStateObj?.attributes?.current_activity || "";

    const sig = JSON.stringify([vr, shieldOn, curActivity, this._activeOrient]);
    if (sig === this._lastSig) return;
    this._lastSig = sig;

    const isVert = this._activeOrient === "vertical";
    const sources = this._config.sources || DEFAULT_SOURCES;
    const activeSrc = sources.find(s => String(s.index) === String(vr.tx0In)) || sources[0];
    const rx0Live = this._isLive(vr.rx0);
    const tx0Live = this._isLive(vr.tx0);
    const tx1Live = this._isLive(vr.tx1);
    const audLive = this._isLive(vr.audout) || this._isLive(vr.aud0);

    const dot = root.getElementById("vrDot");
    const nowTxt = root.getElementById("vrNowText");
    if (dot) dot.className = rx0Live ? "dot live" : "dot";
    if (nowTxt) nowTxt.textContent = rx0Live ? `Playing: ${activeSrc.name}` : `${activeSrc.name} (Idle)`;

    const shPill = root.getElementById("shieldActivityPill");
    if (shPill) {
      if (!shieldEnt) shPill.textContent = "Shield: Unpaired";
      else if (!shieldOn) shPill.textContent = "Shield: Asleep";
      else shPill.textContent = `Shield: ${curActivity.split(".").pop() || "Awake"}`;
    }

    const pwrBtn = root.getElementById("btnShieldPower");
    if (pwrBtn) pwrBtn.className = shieldOn ? "pwr-btn on" : "pwr-btn";

    root.querySelectorAll("[data-src-idx]").forEach(btn => {
      btn.classList.toggle("active", btn.getAttribute("data-src-idx") === String(vr.tx0In));
    });

    if (!this._config.show_infogram) return;

    const tx0Color = (vr.hasMuteSensor ? vr.rawMute0 : true) ? "vid" : "av";
    const tx1Color = (vr.hasMuteSensor ? vr.rawMute1 : true) ? "vid" : "av";
    const resTok = vr.rx0 ? vr.rx0.split(" ")[0] : "Active";

    [0, 1, 2, 3].forEach(i => {
      const box = root.getElementById(`box-in${i}`);
      const sub = root.getElementById(`sub-in${i}`);
      const isSel = String(i) === String(vr.tx0In);
      if (box && sub) {
        if (isSel) {
          box.className.baseVal = "node-box active-av";
          sub.textContent = isVert
            ? (rx0Live ? this._short(resTok, 11) : "Selected")
            : (rx0Live ? this._short(resTok + (vr.aud0 ? " • " + vr.aud0 : ""), 27) : "Selected (Waiting...)");
          this._setWire(`in${i}`, rx0Live, "av");
        } else {
          box.className.baseVal = "node-box";
          sub.textContent = isVert ? "Tap" : "Tap to watch";
          this._setWire(`in${i}`, false, "av");
        }
      }
    });

    const fromUpper = (vr.tx0In === "0" || vr.tx0In === "1");
    const fromLower = (vr.tx0In === "2" || vr.tx0In === "3");
    this._setWire("core-trunk0", rx0Live && fromUpper, "av");
    this._setWire("core-xbar-up", rx0Live && fromLower, "av");
    this._setWire("core-trunk1", false, "av");
    this._setWire("core-xbar-dn", false, "av");

    root.getElementById("portPin0")?.setAttribute("fill", (rx0Live && fromUpper) ? "#d946ef" : "#334155");
    root.getElementById("portPin1")?.setAttribute("fill", (rx0Live && fromLower) ? "#d946ef" : "#334155");
    root.getElementById("splitHub0")?.setAttribute("fill", rx0Live ? "#d946ef" : "#334155");
    root.getElementById("splitHub0")?.setAttribute("stroke", rx0Live ? "#ffffff" : "#1e293b");

    this._setWire("core-tx0", rx0Live && tx0Live, tx0Color);
    this._setWire("tx0", tx0Live, tx0Color);
    this._setWire("core-split", rx0Live && tx1Live, tx1Color);
    this._setWire("tx1", tx1Live, tx1Color);
    this._setWire("core-aud", audLive, "aud");
    this._setWire("aud", audLive, "aud");

    const outMaxLen = isVert ? 13 : 26;
    const bTx0 = root.getElementById("box-tx0");
    if (bTx0) bTx0.className.baseVal = tx0Live ? `node-box active-${tx0Color}` : "node-box";
    const sTx0 = root.getElementById("sub-tx0");
    if (sTx0) sTx0.textContent = tx0Live ? this._short(isVert ? vr.tx0.split(" ")[0] : vr.tx0, outMaxLen) : "Standby";

    const bTx1 = root.getElementById("box-tx1");
    if (bTx1) bTx1.className.baseVal = tx1Live ? `node-box active-${tx1Color}` : "node-box";
    const sTx1 = root.getElementById("sub-tx1");
    if (sTx1) sTx1.textContent = tx1Live ? this._short(isVert ? vr.tx1.split(" ")[0] : vr.tx1, outMaxLen) : "Standby";

    const bAud = root.getElementById("box-aud");
    if (bAud) bAud.className.baseVal = audLive ? "node-box active-aud" : "node-box";
    const sAud = root.getElementById("sub-aud");
    if (sAud) sAud.textContent = audLive ? this._short(vr.aud0 || vr.audout, outMaxLen) : "Quiet";

    const npSrc = root.getElementById("npSource");
    if (npSrc) npSrc.textContent = `${activeSrc.icon || ""} ${activeSrc.name}`;
    const npVid = root.getElementById("npVideo");
    if (npVid) npVid.textContent = rx0Live ? vr.rx0.split(" ").slice(0, 3).join(" ") : "Standby";
    const npAud = root.getElementById("npAudio");
    if (npAud) npAud.textContent = audLive ? (vr.aud0 || vr.audout) : "Idle";
  }

  _escape(s) {
    return String(s || "").replace(/[&<>"']/g, m => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
  }

  getCardSize() {
    return 7;
  }
}

/**
 * Full Home Assistant Visual Card Editor ("Show visual editor" on iOS & Desktop!)
 * Lets you edit/enable/disable/add/remove Shield Quick-Launch buttons, layout mode, and entities visually.
 */
class VRROOMFamilyCardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = null;
  }

  set hass(hass) {
    this._hass = hass;
  }

  setConfig(config) {
    this._config = {
      title: config.title || "Family Theater",
      shield_entity: config.shield_entity || "",
      volume_entity: config.volume_entity || "",
      infogram_layout: config.infogram_layout || "auto",
      remote_first_on_mobile: !!config.remote_first_on_mobile,
      show_infogram: config.show_infogram !== false,
      show_apps: config.show_apps !== false,
      show_search: config.show_search !== false,
      sources: cloneSources(config.sources),
      apps: cloneApps(config.apps),
      ...config
    };
    this._config.apps = cloneApps(config.apps);
    this._render();
  }

  _emit(newConfig) {
    this._config = newConfig;
    this.dispatchEvent(new CustomEvent("config-changed", {
      detail: { config: newConfig },
      bubbles: true,
      composed: true
    }));
  }

  _esc(s) {
    return String(s || "").replace(/[&<>"']/g, m => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
  }

  _render() {
    const c = this._config;
    const apps = c.apps || [];

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
          color: var(--primary-text-color, #e2e8f0);
        }
        .sec {
          background: rgba(128, 128, 128, 0.08);
          border: 1px solid rgba(128, 128, 128, 0.22);
          border-radius: 10px;
          padding: 12px;
          margin-bottom: 12px;
        }
        .sec-title {
          font-size: 0.85rem;
          font-weight: 700;
          text-transform: uppercase;
          letter-spacing: 0.04em;
          margin-bottom: 10px;
          color: #38bdf8;
        }
        .grid-2 {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
          gap: 10px;
        }
        label.field {
          display: flex;
          flex-direction: column;
          gap: 4px;
          font-size: 0.78rem;
        }
        input[type="text"], select {
          padding: 7px 9px;
          border-radius: 6px;
          border: 1px solid rgba(128, 128, 128, 0.35);
          background: var(--card-background-color, #11192c);
          color: var(--primary-text-color, #fff);
          font-size: 0.85rem;
        }
        .toggles {
          display: flex;
          flex-wrap: wrap;
          gap: 14px;
          margin-top: 10px;
          font-size: 0.83rem;
        }
        .toggles label {
          display: inline-flex;
          align-items: center;
          gap: 6px;
          cursor: pointer;
        }
        .app-row {
          background: rgba(0, 0, 0, 0.18);
          border: 1px solid rgba(128, 128, 128, 0.22);
          border-radius: 8px;
          padding: 9px;
          margin-bottom: 8px;
        }
        .app-row.disabled { opacity: 0.5; }
        .app-top {
          display: flex;
          flex-wrap: wrap;
          align-items: center;
          gap: 6px;
          margin-bottom: 6px;
        }
        .app-bot {
          display: flex;
          flex-wrap: wrap;
          gap: 6px;
          align-items: center;
        }
        .btn {
          padding: 6px 11px;
          border-radius: 6px;
          border: 1px solid rgba(56, 189, 248, 0.5);
          background: rgba(56, 189, 248, 0.15);
          color: var(--primary-text-color, #fff);
          font-size: 0.78rem;
          font-weight: 700;
          cursor: pointer;
        }
        .btn-del {
          border-color: rgba(239, 68, 68, 0.5);
          background: rgba(239, 68, 68, 0.15);
          padding: 5px 8px;
        }
      </style>

      <div class="sec">
        <div class="sec-title">Layout & Entities</div>
        <div class="grid-2">
          <label class="field">
            <span>Card Title</span>
            <input type="text" id="edTitle" value="${this._esc(c.title)}" />
          </label>
          <label class="field">
            <span>Infogram Orientation</span>
            <select id="edLayout">
              <option value="auto" ${c.infogram_layout === "auto" ? "selected" : ""}>Auto (Vertical on Mobile, Wide on PC)</option>
              <option value="vertical" ${c.infogram_layout === "vertical" ? "selected" : ""}>Always Vertical (Top-to-Bottom)</option>
              <option value="horizontal" ${c.infogram_layout === "horizontal" ? "selected" : ""}>Always Horizontal (Left-to-Right)</option>
            </select>
          </label>
          <label class="field">
            <span>Shield Remote Entity (blank = auto)</span>
            <input type="text" id="edShield" placeholder="remote.shield" value="${this._esc(c.shield_entity)}" />
          </label>
          <label class="field">
            <span>Volume Entity (optional TV/Soundbar)</span>
            <input type="text" id="edVol" placeholder="media_player.lg_c4" value="${this._esc(c.volume_entity)}" />
          </label>
        </div>

        <div class="toggles">
          <label><input type="checkbox" id="edShowInfo" ${c.show_infogram !== false ? "checked" : ""} /> Show Signal Infogram</label>
          <label><input type="checkbox" id="edRemFirst" ${c.remote_first_on_mobile ? "checked" : ""} /> Show Remote Above Infogram on Mobile</label>
          <label><input type="checkbox" id="edShowApps" ${c.show_apps !== false ? "checked" : ""} /> <strong>Show Shield Quick-Launch Buttons</strong></label>
          <label><input type="checkbox" id="edShowSearch" ${c.show_search !== false ? "checked" : ""} /> Show Keyboard Search Box</label>
        </div>
      </div>

      <div class="sec">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
          <div class="sec-title" style="margin:0;">Shield Quick-Launch Buttons (Enable / Edit / Reorder)</div>
          <button class="btn" id="btnAddApp">+ Add Button</button>
        </div>

        <div id="appsContainer">
          ${apps.map((a, idx) => `
            <div class="app-row ${a.enabled === false ? "disabled" : ""}">
              <div class="app-top">
                <input type="checkbox" data-app-en="${idx}" ${a.enabled !== false ? "checked" : ""} title="Enable or disable this button" />
                <input type="text" data-app-icon="${idx}" value="${this._esc(a.icon)}" style="width:42px;text-align:center;" title="Icon / Emoji" />
                <input type="text" data-app-name="${idx}" value="${this._esc(a.name)}" placeholder="Button Label" style="flex:1;min-width:95px;" />
                <input type="color" data-app-color="${idx}" value="${this._esc(a.color || "#38bdf8")}" style="width:34px;height:30px;padding:0;border:none;background:none;cursor:pointer;" />
                <button class="btn btn-del" data-app-del="${idx}" title="Remove button">✕</button>
              </div>
              <div class="app-bot">
                <input type="text" data-app-act="${idx}" value="${this._esc(a.activity)}" placeholder="Android package ID or URL (e.g. com.disney.disneyplus)" style="flex:1;min-width:170px;font-family:monospace;font-size:0.76rem;" />
                <select data-app-preset="${idx}" style="max-width:165px;font-size:0.75rem;">
                  ${APP_PRESETS.map((p, pIdx) => `<option value="${pIdx}">${this._esc(p.label)}</option>`).join("")}
                </select>
              </div>
            </div>
          `).join("")}
        </div>
      </div>
    `;

    const r = this.shadowRoot;
    r.getElementById("edTitle").addEventListener("change", (e) => this._emit({ ...c, title: e.target.value }));
    r.getElementById("edLayout").addEventListener("change", (e) => this._emit({ ...c, infogram_layout: e.target.value }));
    r.getElementById("edShield").addEventListener("change", (e) => this._emit({ ...c, shield_entity: e.target.value.trim() }));
    r.getElementById("edVol").addEventListener("change", (e) => this._emit({ ...c, volume_entity: e.target.value.trim() }));
    r.getElementById("edShowInfo").addEventListener("change", (e) => this._emit({ ...c, show_infogram: e.target.checked }));
    r.getElementById("edRemFirst").addEventListener("change", (e) => this._emit({ ...c, remote_first_on_mobile: e.target.checked }));
    r.getElementById("edShowApps").addEventListener("change", (e) => {
      this._emit({ ...c, show_apps: e.target.checked });
      this._render();
    });
    r.getElementById("edShowSearch").addEventListener("change", (e) => this._emit({ ...c, show_search: e.target.checked }));

    r.getElementById("btnAddApp").addEventListener("click", () => {
      const nextApps = [...apps, { name: "New App", enabled: true, color: "#38bdf8", activity: "", icon: "▶" }];
      this._emit({ ...c, apps: nextApps });
      this._render();
    });

    const updateAppField = (idx, patch, rerender = false) => {
      const nextApps = apps.map((item, i) => (i === idx ? { ...item, ...patch } : item));
      this._emit({ ...c, apps: nextApps });
      if (rerender) this._render();
    };

    r.querySelectorAll("[data-app-en]").forEach(el => {
      el.addEventListener("change", (e) => updateAppField(parseInt(el.dataset.appEn, 10), { enabled: e.target.checked }, true));
    });
    r.querySelectorAll("[data-app-icon]").forEach(el => {
      el.addEventListener("change", (e) => updateAppField(parseInt(el.dataset.appIcon, 10), { icon: e.target.value }));
    });
    r.querySelectorAll("[data-app-name]").forEach(el => {
      el.addEventListener("change", (e) => updateAppField(parseInt(el.dataset.appName, 10), { name: e.target.value }));
    });
    r.querySelectorAll("[data-app-color]").forEach(el => {
      el.addEventListener("change", (e) => updateAppField(parseInt(el.dataset.appColor, 10), { color: e.target.value }));
    });
    r.querySelectorAll("[data-app-act]").forEach(el => {
      el.addEventListener("change", (e) => updateAppField(parseInt(el.dataset.appAct, 10), { activity: e.target.value.trim() }));
    });
    r.querySelectorAll("[data-app-preset]").forEach(el => {
      el.addEventListener("change", (e) => {
        const p = APP_PRESETS[parseInt(e.target.value, 10)];
        if (p && p.activity) {
          updateAppField(parseInt(el.dataset.appPreset, 10), {
            name: p.name,
            activity: p.activity,
            icon: p.icon,
            color: p.color,
            enabled: true
          }, true);
        }
      });
    });
    r.querySelectorAll("[data-app-del]").forEach(el => {
      el.addEventListener("click", () => {
        const idx = parseInt(el.dataset.appDel, 10);
        const nextApps = apps.filter((_, i) => i !== idx);
        this._emit({ ...c, apps: nextApps });
        this._render();
      });
    });
  }
}

if (!customElements.get("vrroom-family-card-editor")) {
  customElements.define("vrroom-family-card-editor", VRROOMFamilyCardEditor);
}
if (!customElements.get("vrroom-family-card")) {
  customElements.define("vrroom-family-card", VRROOMFamilyCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some(c => c.type === "vrroom-family-card")) {
  window.customCards.push({
    type: "vrroom-family-card",
    name: "VRROOM Family Theater & Shield Remote",
    description: "Mobile-responsive HDMI 2.1 source switcher, Auto/Vertical VRROOM signal infogram, and customizable NVIDIA Shield remote.",
    preview: true
  });
}
