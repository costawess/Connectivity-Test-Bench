# Validation

All 156 automated tests passed on 3 December 2026 using Python 3.14.7.

Run the complete automated suite:

```sh
python -B -m unittest discover -v
```

Tests use simulated services, isolated databases and local HTTP/WebSocket fixtures. They cover configuration, acquisition, storage, exports, access control, protocol integrations, Overview charts, battery analysis, network maps and commissioning.

Browser checks have covered desktop and mobile layouts, navigation, charts, tooltips, search and map controls. The Docker image and installed Home Assistant environment must still be checked with real devices; reported network topology and activity depend on the data exposed by each device and service.
