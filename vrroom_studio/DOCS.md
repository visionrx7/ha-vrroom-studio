# VRROOM Studio Documentation

## Overview
VRROOM Studio connects persistently to your **HDFury VRROOM** over TCP port `2222` (`ipinterrupt on`) and HTTP port `80` CGI endpoints to deliver sub-second telemetry, matrix switching, CTA-861 EDID binary verification & slot uploads, Dolby Vision / LLDV metadata management, and Home Assistant automation integration.

## Configuration Options

| Option | Default | Description |
| :--- | :--- | :--- |
| `vrroom_host` | `192.168.1.100` | Static IP or DHCP reservation of your HDFury VRROOM. |
| `vrroom_tcp_port` | `2222` | Raw ASCII TCP socket port on the VRROOM. |
| `enable_ip_interrupt` | `true` | Enables instant unsolicited push updates whenever HDMI signal parameters change. |
| `enable_mqtt_discovery` | `true` | Publishes native Home Assistant sensors, input selectors, and buttons via Mosquitto MQTT. |
| `poll_interval_sec` | `15` | Periodic full register synchronization interval. |
| `input_0_name` .. `input_3_name` | Custom | Friendly labels displayed across the Ingress UI and Home Assistant `select` entities. |

## Home Assistant Event Bus Automations
Whenever VRROOM pushes a state transition on `rx0`, `rx1`, `tx0`, `tx1`, `earc`, `insel`, `opmode`, or `hdr`, VRROOM Studio fires a `vrroom_signal_change` event on the Home Assistant Event Bus:

```yaml
automation:
  - alias: "Dim Theater Lights on Dolby Vision Signal"
    trigger:
      - platform: event
        event_type: vrroom_signal_change
    condition:
      - condition: template
        value_template: "{{ 'DV' in trigger.event.data.value or 'LLDV' in trigger.event.data.value }}"
    action:
      - action: scene.turn_on
        target:
          entity_id: scene.theater_dolby_vision
```

## Backups
Snapshots created from the Ingress toolbar are stored in `/backup/vrroom_studio/` so they are automatically included in Home Assistant OS Backups.
