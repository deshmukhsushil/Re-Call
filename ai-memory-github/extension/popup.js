const statusEl = document.getElementById('status');
const button = document.getElementById('archiveBtn');
const settingsButton = document.getElementById('settingsBtn');
const DEFAULT_SERVER_URL = 'http://127.0.0.1:8765';

function setStatus(text) {
  statusEl.textContent = text;
}

async function getServerBase() {
  const stored = await chrome.storage.local.get({serverUrl: ''});
  const value = (stored.serverUrl || '').trim();
  if (!value) return DEFAULT_SERVER_URL;
  const url = new URL(value);
  return url.href.replace(/\/$/, '');
}

settingsButton.addEventListener('click', () => {
  if (chrome.runtime.openOptionsPage) chrome.runtime.openOptionsPage();
});

// IMPORTANT: everything inside extractPageText must be self-contained.
// chrome.scripting.executeScript serialises this function into the page;
// it cannot call helper functions defined in the popup script.
function extractPageText() {
  const clean = (value) => (value || '').replace(/\n{3,}/g, '\n\n').trim();
  const textOf = (element) => clean(element ? (element.innerText || element.textContent || '') : '');
  const hostname = location.hostname.toLowerCase();
  const isMistral = hostname.includes('mistral.ai');
  const isSlack = hostname.includes('slack');

  function roleFor(node) {
    const hints = [
      node.getAttribute && node.getAttribute('data-message-author-role'),
      node.getAttribute && node.getAttribute('data-testid'),
      node.getAttribute && node.getAttribute('data-turn-role'),
      node.tagName,
      node.className && String(node.className)
    ].filter(Boolean).join(' ').toLowerCase();

    if (/user|human|query/.test(hints)) return 'user';
    if (/assistant|model|bot/.test(hints)) return 'assistant';
    if (/system/.test(hints)) return 'system';
    if (/developer/.test(hints)) return 'developer';
    if (/tool|function/.test(hints)) return 'tool';
    return 'unknown';
  }

  function contentFor(node, role) {
    if (isMistral) {
      if (role === 'user') {
        return textOf(node.querySelector('.select-text') || node.querySelector('.whitespace-pre-wrap') || node);
      }
      if (role === 'assistant') {
        return textOf(node.querySelector('[data-message-part-type="answer"]') || node);
      }
    }
    return textOf(node);
  }

  function toolsFor(node) {
    const selector = [
      '[data-message-part-type]:not([data-message-part-type="answer"])',
      '[data-tool-name]',
      '[data-tool-type]',
      '[data-testid*="tool" i]',
      '[data-testid*="activity" i]',
      '[class*="tool-call" i]',
      '[class*="tool_call" i]',
      '[class*="tool-result" i]',
      '[class*="tool_result" i]',
      '[class*="activity-step" i]',
      'details'
    ].join(',');

    const candidates = [...node.querySelectorAll(selector)];
    const tools = [];
    const seen = new Set();

    for (const candidate of candidates) {
      // Keep only the outermost matching block to avoid nested duplicates.
      if (candidates.some((other) => other !== candidate && other.contains(candidate))) continue;

      let name = '';
      let detail = '';

      if (candidate.tagName === 'DETAILS') {
        const summary = candidate.querySelector('summary');
        name = textOf(summary) || 'Tool/activity';
        detail = textOf(candidate);
        if (summary) detail = clean(detail.replace(textOf(summary), ''));
      } else {
        name =
          candidate.getAttribute('data-tool-name') ||
          candidate.getAttribute('data-tool-type') ||
          candidate.getAttribute('data-message-part-type') ||
          candidate.getAttribute('aria-label') ||
          candidate.getAttribute('title') ||
          '';
        detail = textOf(candidate);
        if (!name && detail) name = detail.split('\n')[0];
        if (detail === name) detail = '';
      }

      name = clean(name).slice(0, 160);
      detail = clean(detail).slice(0, 4000);
      if (!name && !detail) continue;
      if (/^(copy|like|dislike|share|download|regenerate|edit|retry)$/i.test(name)) continue;

      const key = `${name}\u0000${detail}`;
      if (seen.has(key)) continue;
      seen.add(key);

      const tool = {};
      if (name) tool.name = name;
      if (detail) tool.detail = detail;
      tools.push(tool);
    }

    return tools;
  }

  const selected = window.getSelection ? window.getSelection().toString().trim() : '';
  let messages = [];

  if (selected) {
    messages = [{sequence: 1, role: 'unknown', content: selected}];
  } else {
    let selector = [
      '[data-message-author-role]',
      '[data-testid="conversation-turn"]',
      '[data-testid="human-turn"]',
      '[data-testid="assistant-turn"]',
      'user-query',
      'model-response',
      '[data-turn-role]',
      '.chat-turn',
      '[class*="message-content"]'
    ].join(',');

    if (isMistral) {
      selector = '[data-message-author-role]';
    } else if (isSlack) {
      selector = [
        '[class*="p-message_pane_message__message"]',
        '[class*="p-threads_view_message"]',
        '[data-qa="message_container"]'
      ].join(',');
    }

    const nodes = [...document.querySelectorAll(selector)];
    const seenMessages = new Set();

    for (const node of nodes) {
      const role = roleFor(node);
      const content = contentFor(node, role);
      const tools = toolsFor(node);
      if (!content && !tools.length) continue;
      const key = JSON.stringify({role, content, tools});
      if (seenMessages.has(key)) continue;
      seenMessages.add(key);

      const message = {sequence: messages.length + 1, role, content};
      if (tools.length) message.tools = tools;
      messages.push(message);
    }

    if (!messages.length) {
      const fallback = textOf(document.body);
      if (fallback) messages = [{sequence: 1, role: 'unknown', content: fallback}];
    }
  }

  const rawParts = messages.map((message) => {
    const toolText = (message.tools || []).map((tool) => {
      const name = typeof tool === 'string' ? tool : (tool.name || 'tool');
      const detail = typeof tool === 'string' ? '' : (tool.detail || '');
      return detail ? `${name} — ${detail}` : name;
    });
    return `${message.role.toUpperCase()}:\n${message.content}${toolText.length ? `\n[Tools: ${toolText.join('; ')}]` : ''}`;
  });

  return {
    messages,
    raw: clean(rawParts.join('\n\n')).slice(0, 250000),
    title: document.title || 'Captured conversation'
  };
}

async function archiveCurrentPage() {
  button.disabled = true;
  setStatus('Reading this page locally…');

  try {
    const serverBase = await getServerBase();
    const tokenResponse = await fetch(`${serverBase}/api/token`, {
      headers: {'X-AI-Memory-Client': 'extension'}
    });
    if (!tokenResponse.ok) throw new Error('AI Memory is not running at the configured server URL.');
    const {token} = await tokenResponse.json();

    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    if (!tab || !tab.id) throw new Error('No active tab found.');

    const [{result}] = await chrome.scripting.executeScript({
      target: {tabId: tab.id},
      func: extractPageText
    });

    if (!result || !result.messages || !result.messages.length) {
      throw new Error('No readable conversation messages found on this page.');
    }

    const response = await fetch(`${serverBase}/api/archive`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-AI-Memory-Token': token
      },
      body: JSON.stringify({
        topic: 'inbox',
        title: result.title,
        summary: result.raw.slice(0, 4000),
        raw: result.raw,
        transcript: {
          schema_version: 1,
          messages: result.messages
        },
        tags: ['extension', 'capture']
      })
    });

    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || 'Archive failed.');
    setStatus(data.duplicate ? `Already archived as #${data.id}.` : `Saved as conversation #${data.id}.`);
  } catch (error) {
    setStatus(error.message || 'Archive failed.');
  } finally {
    button.disabled = false;
  }
}

button.addEventListener('click', archiveCurrentPage);
