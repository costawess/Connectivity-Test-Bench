/* HNL sidebar icon. Derived from the cyan artwork of icon.png.
 * Load globally through frontend.extra_module_url, not a dashboard resource.
 * In the sidebar, this app uses the average cyan of its logo. Other icons are unchanged.
 */
const icon = Object.freeze({viewBox: '0 0 128 128', path: "M74 2h1v1h-1zM77 2h18v1h-18zM15 3h97v1h-97zM13 4h102v1h-102zM11 5h9v1h-9zM108 5h9v1h-9zM10 6h6v1h-6zM112 6h6v1h-6zM9 7h4v1h-4zM114 7h5v1h-5zM7 8h5v1h-5zM116 8h4v1h-4zM7 9h4v1h-4zM117 9h4v1h-4zM6 10h4v1h-4zM118 10h4v1h-4zM5 11h4v1h-4zM119 11h4v1h-4zM4 12h4v1h-4zM120 12h3v1h-3zM4 13h3v1h-3zM121 13h3v2h-3zM3 14h4v1h-4zM3 15h3v2h-3zM122 15h3v2h-3zM123 17h2v1h-2zM2 17h3v5h-3zM15 40h7v1h-7zM42 40h6v1h-6zM50 40h9v1h-9zM93 40h7v1h-7zM78 40h8v2h-8zM41 41h7v1h-7zM50 41h10v1h-10zM92 41h8v1h-8zM14 41h8v2h-8zM40 42h8v1h-8zM50 42h11v1h-11zM77 42h9v1h-9zM91 42h9v1h-9zM13 43h9v1h-9zM39 43h9v1h-9zM50 43h12v1h-12zM90 43h10v1h-10zM12 44h10v1h-10zM38 44h10v1h-10zM50 44h13v2h-13zM11 45h11v1h-11zM50 46h14v1h-14zM50 47h15v1h-15zM50 48h16v1h-16zM50 49h17v2h-17zM50 51h18v1h-18zM50 52h19v1h-19zM37 45h11v9h-11zM10 46h12v8h-12zM50 53h20v1h-20zM50 54h21v2h-21zM50 56h22v1h-22zM50 57h23v1h-23zM50 58h24v1h-24zM76 43h10v17h-10zM50 59h25v1h-25zM50 60h36v1h-36zM62 61h24v1h-24zM63 62h23v1h-23zM64 63h22v1h-22zM10 54h38v11h-38zM65 64h21v2h-21zM66 66h20v1h-20zM67 67h19v1h-19zM89 44h11v25h-11zM68 68h18v1h-18zM69 69h17v2h-17zM89 69h30v2h-30zM70 71h16v1h-16zM89 71h29v1h-29zM71 72h15v1h-15zM89 72h28v2h-28zM72 73h14v1h-14zM73 74h13v2h-13zM89 74h27v2h-27zM74 76h12v1h-12zM89 76h26v1h-26zM75 77h11v1h-11zM50 61h11v18h-11zM10 65h12v14h-12zM89 77h25v2h-25zM76 78h10v1h-10zM37 65h11v15h-11zM11 79h11v1h-11zM51 79h10v1h-10zM77 79h9v1h-9zM89 79h24v1h-24zM62 83h3v1h-3zM61 84h6v1h-6zM60 85h3v1h-3zM65 85h3v1h-3zM59 86h3v1h-3zM66 86h2v1h-2zM16 87h2v1h-2zM52 87h10v1h-10zM66 87h10v1h-10zM109 87h3v1h-3zM14 88h6v1h-6zM50 88h12v1h-12zM66 88h11v1h-11zM108 88h6v1h-6zM14 89h2v1h-2zM18 89h3v1h-3zM49 89h4v1h-4zM60 89h3v1h-3zM65 89h3v1h-3zM75 89h4v1h-4zM107 89h3v1h-3zM112 89h2v1h-2zM19 90h32v1h-32zM61 90h6v1h-6zM77 90h32v1h-32zM113 90h2v2h-2zM19 91h30v1h-30zM62 91h4v1h-4zM79 91h30v1h-30zM13 90h2v3h-2zM19 92h2v1h-2zM107 92h2v1h-2zM112 92h3v1h-3zM14 93h6v1h-6zM107 93h7v1h-7zM15 94h4v1h-4zM108 94h5v1h-5zM2 22h2v85h-2zM123 18h3v92h-3zM2 107h3v4h-3zM123 110h2v1h-2zM3 111h3v2h-3zM122 111h3v2h-3zM4 113h3v2h-3zM121 113h3v2h-3zM5 115h3v1h-3zM120 115h3v1h-3zM5 116h4v1h-4zM119 116h4v1h-4zM6 117h4v1h-4zM118 117h4v1h-4zM7 118h4v1h-4zM117 118h4v1h-4zM8 119h4v1h-4zM116 119h4v1h-4zM9 120h5v1h-5zM114 120h5v1h-5zM10 121h6v1h-6zM112 121h6v1h-6zM12 122h104v1h-104zM13 123h101v1h-101zM16 124h96v1h-96z"});
let sheet;
function useLogoColor() {
  try {
    const main = document.querySelector('home-assistant')?.shadowRoot?.querySelector('home-assistant-main');
    const root = main?.shadowRoot?.querySelector('ha-sidebar')?.shadowRoot;
    if (!root) return;
    if (!sheet) {
      // Home Assistant can reuse an icon element for another app, so select this app by its ID.
      const created = new CSSStyleSheet();
      created.replaceSync('[id^="sidebar-panel-"][id$="connectivity_test_bench"] > ha-icon{--icon-primary-color:#02eaf4}');
      sheet = created;
    }
    if (!root.adoptedStyleSheets.includes(sheet)) root.adoptedStyleSheets = [...root.adoptedStyleSheets, sheet];
  } catch { /* If the sidebar changes, the icon keeps the theme color. */ }
}
window.customIcons = window.customIcons || {};
window.customIcons.hnl = {
  getIcon: async (name) => {
    if (name !== 'logo') return {path: ''};
    useLogoColor();
    return icon;
  },
  getIconList: async () => [{name: 'logo', keywords: ['HNL', 'connectivity', 'network', 'lab']}],
};
