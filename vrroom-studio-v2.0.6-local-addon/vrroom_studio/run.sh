#!/command/with-contenv bashio
# shellcheck shell=bash
set -e

export VRROOM_HOST="$(bashio::config 'vrroom_host')"
export VRROOM_PORT="$(bashio::config 'vrroom_tcp_port')"
export LG_TV_HOST="$(bashio::config 'lg_tv_host')"
export LG_SSH_PORT="$(bashio::config 'lg_ssh_port')"
export LG_SSH_PASSWORD="$(bashio::config 'lg_ssh_password')"

if bashio::config.has_value 'hyperhdr.name'; then
    export HYPERHDR_NAME="$(bashio::config 'hyperhdr.name')"
fi
if bashio::config.has_value 'hyperhdr.host'; then
    export HYPERHDR_HOST="$(bashio::config 'hyperhdr.host')"
fi
if bashio::config.has_value 'hyperhdr.rpc_port'; then
    export HYPERHDR_RPC_PORT="$(bashio::config 'hyperhdr.rpc_port')"
fi
if bashio::config.has_value 'hyperhdr.service_mode'; then
    export HYPERHDR_SERVICE_MODE="$(bashio::config 'hyperhdr.service_mode')"
fi
if bashio::config.has_value 'hyperhdr.lut_path'; then
    export HYPERHDR_LUT_PATH="$(bashio::config 'hyperhdr.lut_path')"
fi
if bashio::config.has_value 'hyperhdr.ssh_port'; then
    export HYPERHDR_SSH_PORT="$(bashio::config 'hyperhdr.ssh_port')"
fi
if bashio::config.has_value 'hyperhdr.ssh_user'; then
    export HYPERHDR_SSH_USER="$(bashio::config 'hyperhdr.ssh_user')"
fi
if bashio::config.has_value 'hyperhdr.ssh_password'; then
    export HYPERHDR_SSH_PASSWORD="$(bashio::config 'hyperhdr.ssh_password')"
fi

export IP_INTERRUPT="$(bashio::config 'enable_ip_interrupt')"
export ENABLE_MQTT="$(bashio::config 'enable_mqtt_discovery')"
export AUTO_EARC_GUARD="$(bashio::config 'auto_earc_guard')"
export POLL_INTERVAL="$(bashio::config 'poll_interval_sec')"
export INPUT_0_NAME="$(bashio::config 'input_0_name')"
export INPUT_1_NAME="$(bashio::config 'input_1_name')"
export INPUT_2_NAME="$(bashio::config 'input_2_name')"
export INPUT_3_NAME="$(bashio::config 'input_3_name')"

if bashio::var.true "${ENABLE_MQTT}" && bashio::services.available "mqtt"; then
    export MQTT_HOST="$(bashio::services 'mqtt' 'host')"
    export MQTT_PORT="$(bashio::services 'mqtt' 'port')"
    export MQTT_USER="$(bashio::services 'mqtt' 'username')"
    export MQTT_PASS="$(bashio::services 'mqtt' 'password')"
    bashio::log.info "MQTT service detected at ${MQTT_HOST}:${MQTT_PORT} — Auto-Discovery enabled."
else
    export ENABLE_MQTT="false"
    bashio::log.info "MQTT service unavailable or disabled — running in Ingress + Event Bus mode."
fi

mkdir -p /backup/vrroom_studio
if [ -d /homeassistant ]; then
    mkdir -p /homeassistant/www
    cp -f /app/static/vrroom-family-card.js /homeassistant/www/vrroom-family-card.js
    bashio::log.info 'Auto-installed /homeassistant/www/vrroom-family-card.js (/local/vrroom-family-card.js)!'
elif [ -d /config ]; then
    mkdir -p /config/www
    cp -f /app/static/vrroom-family-card.js /config/www/vrroom-family-card.js
    bashio::log.info 'Auto-installed /config/www/vrroom-family-card.js (/local/vrroom-family-card.js)!'
fi

bashio::log.info "Starting VRROOM Studio v2.0.6 Ingress Server (VRROOM: ${VRROOM_HOST}, HyperHDR: ${HYPERHDR_NAME:-Pi 3B} @ ${HYPERHDR_HOST:-192.168.1.145})..."
exec uvicorn main:app --host 0.0.0.0 --port 8099 --no-access-log
