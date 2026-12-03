# HNL sidebar logo

The sidebar icon is registered globally in Home Assistant because an app iframe cannot supply icons before it is opened. The custom icon is hnl:logo, a monochrome vector derived from the cyan artwork of icon.png. In the sidebar, it uses #02eaf4, the average cyan of the app logo. Home Assistant supports only one color, so the gradient is not included. The module adds one style rule for this app only. If a future Home Assistant version changes the sidebar, the icon uses the theme color.

## Installation

1. Copy hnl-icons.js to /config/www/hnl-icons.js.
2. Add the module under your existing frontend configuration. Preserve other frontend settings:

```yaml
frontend:
  themes: !include_dir_merge_named themes
  extra_module_url:
    - /local/hnl-icons.js?v=0.0.1
```

3. Update/rebuild the Connectivity Test Bench app with panel_icon: hnl:logo in its manifest.
4. Check the Home Assistant configuration, restart Home Assistant to load the frontend module, and fully reload the browser or reopen the Companion app.

This registration works before opening the app. No HACS dependency, custom integration, iframe-to-parent modification, or replacement of other icons is used. Dashboard resources alone are insufficient because the sidebar also loads on other HA pages.

The prepared module and SVG contain no network requests or access to HA state. The existing app PNG assets remain unchanged. Back up configuration.yaml before editing it. If the prepared backup configuration.yaml.hnl-sidebar.bak exists, it contains the configuration before this registration.

## Rollback

Remove /local/hnl-icons.js from frontend.extra_module_url and restore panel_icon: mdi:signal-distance-variant in the app manifest. Restart HA and reload the frontend after applying the configuration. The www file can remain unused.

References: [HA frontend module configuration](https://www.home-assistant.io/integrations/frontend/), [HA custom icon API](https://github.com/home-assistant/frontend/blob/dev/src/data/custom_icons.ts), [Supervisor panel icon schema](https://github.com/home-assistant/supervisor/blob/main/supervisor/apps/validate.py).
