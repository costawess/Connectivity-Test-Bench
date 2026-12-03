FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY access_control.py access.js ha_client.py network_probes.py protocol_core.py protocol_bluetooth.py protocol_zigbee.py protocol_wifi.py protocol_app.py server.py matter_client.py matter_commands.py experiment_config.py experiment_storage.py experiment_manager.py thread_overview.py thread_map.py thread_battery.py matter_commissioning.py index.html app.js help.js framework.js framework_charts.js overview.js thread_map.js battery.js commissioning.js style.css framework.css overview.css thread_map.css battery.css commissioning.css protocols.js protocols.css icon.png logo.png favicon.png ./
EXPOSE 8099 8100
CMD ["python", "-u", "server.py"]
