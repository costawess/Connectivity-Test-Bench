# Connectivity Test Bench

**Version 0.0.1** | by Wesley Costa

A local Home Assistant app for testing Matter/Thread, Bluetooth/BLE, Zigbee and Wi-Fi devices.

## Features

- Connectivity measurements, experiments, charts and CSV/JSON/ZIP exports.
- Thread network map, observed activity and connectivity alerts.
- Battery history, drain estimates and remaining battery life.
- Matter device commissioning, removal and device commands.
- Named experiment profiles and persistent results.

## Install on Home Assistant / RPi

Clone this repository into Home Assistant's local apps/add-ons directory:

```sh
git clone git@github.com:costawess/Connectivity-Test-Bench.git connectivity_test_bench
```

Refresh the local app store, install **Connectivity Test Bench** and start it. Open the app through Home Assistant. For updates, run `git pull --ff-only` inside this folder, then update/rebuild the app and reload its page.

The Matter workspace requires Home Assistant's Matter Server. The default URL is `ws://core-matter-server:5580/ws`; change `matter_url` in the app options if necessary. Device names, battery history and supported protocol integrations use the Home Assistant API. Bluetooth and Zigbee availability depends on the configured adapters and integrations.

Optional direct browser access uses port **8100** and requires setting `web_password` in the app options. The normal Home Assistant ingress access remains available. Keep direct access on your local network.

Profiles and results are stored in the installed app's persistent `/data` directory. They are excluded from Git. The optional sidebar icon setup is documented in [sidebar/README.md](sidebar/README.md).

## Development

Requires Python 3.12 or newer:

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -B -m unittest discover -v
```

The included Dockerfile packages the app for Home Assistant. Automated tests use simulated services; real radio behavior and the installed Home Assistant environment still need validation.

## Versioning

This repository starts at **0.0.1**. When releasing a new version, update `config.yaml`, `VERSION` in `experiment_config.py`, the version/date in the `index.html` header, and this README. Record the change in `CHANGELOG.md`.
