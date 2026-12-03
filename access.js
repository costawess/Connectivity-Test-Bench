/* Direct browser access: return to sign-in when a session ends, sign out, and correct HA links. */
(async () => {
'use strict';
const ready = new Promise(resolve => document.addEventListener('DOMContentLoaded', resolve, {once: true}));
const send = window.fetch.bind(window);
window.fetch = async (...request) => {
  const response = await send(...request);
  // Only this app sends this header. Other 401 responses are left unchanged.
  if (response.status === 401 && response.headers.has('X-Login-Required')) location.assign('login');
  return response;
};
let access;
try {
  const response = await window.fetch('api/access');
  if (!response.ok) return;
  access = await response.json();
} catch { return; } // Each workspace displays connection errors.
if (access.mode !== 'direct') return;
await ready;

// Home Assistant has another origin in this mode. Hide its links when its address is unknown.
window.homeAssistantUrl = access.home_assistant_url;
window.showDevice?.();

const form = document.createElement('form'), button = document.createElement('button');
form.method = 'post';
form.action = 'logout';
form.className = 'sign-out';
button.type = 'submit';
button.textContent = 'Sign out';
form.append(button);
document.querySelector('.app-header').append(form);
window.AppHelp?.action(button, ['Sign out', 'End this browser session. Running experiments continue.',
  'Opening the app through Home Assistant uses the Home Assistant login and is not affected.']);
})();
