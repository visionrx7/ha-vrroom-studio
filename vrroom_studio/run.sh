#!/command/with-contenv bashio
# shellcheck shell=bash
set -e

export VRROOM_HOST="$(bashio::config 'vrroom_host')"
export VRROOM_PORT="$(bashio::config 'vrroom_tcp_port')"
export IP_INTERRUPT="$(bashio::config 'enable_ip_interrupt')"
export ENABLE_MQTT="$(bashio::config 'enable_mqtt_discovery')"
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

bashio::log.info "Starting VRROOM Studio Ingress Server (target ${VRROOM_HOST}:${VRROOM_PORT})..."
exec uvicorn main:app --host 0.0.0.0 --port 8099 --no-access-log
