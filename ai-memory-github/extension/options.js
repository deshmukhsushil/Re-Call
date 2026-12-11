const input = document.getElementById('serverUrl');
const statusEl = document.getElementById('status');
function setStatus(text) {
  statusEl.textContent = text;
}

function normaliseServerUrl(value) {
  const trimmed = (value || '').trim();
  if (!trimmed) return '';
  const url = new URL(trimmed);
  if (!['http:', 'https:'].includes(url.protocol)) {
    throw new Error('Use an http:// or https:// server URL.');
  }
  if (url.username || url.password) {
    throw new Error('Do not embed credentials in the server URL.');
  }
  url.hash = '';
  url.search = '';
  return url.href.replace(/\/$/, '');
}

function isRemotePlainHttp(urlText) {
  try {
    const url = new URL(urlText);
    if (url.protocol !== 'http:') return false;
    const host = url.hostname.toLowerCase();
    return !(
      host === 'localhost' ||
      host === '::1' ||
      host.startsWith('127.') ||
      host.endsWith('.local') ||
      host.endsWith('.ts.net')
    );
  } catch {
    return false;
  }
}

chrome.storage.local.get({serverUrl: ''}, ({serverUrl}) => {
  input.value = serverUrl || '';
});

document.getElementById('saveBtn').addEventListener('click', async () => {
  try {
    const serverUrl = normaliseServerUrl(input.value);
    if (!serverUrl) {
      await chrome.storage.local.set({serverUrl: ''});
      setStatus('Cleared. Enter SERVER URL when you are ready to connect an AI Memory server.');
      return;
    }
    const origin = new URL(serverUrl).origin;
    const granted = await chrome.permissions.request({origins: [`${origin}/*`]});
    if (!granted) throw new Error('Permission for that server origin was not granted.');

    await chrome.storage.local.set({serverUrl});
    setStatus(
      isRemotePlainHttp(serverUrl)
        ? 'Saved with a warning: plain HTTP to a remote address can expose captures in transit.'
        : 'Settings saved.'
    );
  } catch (error) {
    setStatus(error.message || 'Could not save settings.');
  }
});
