# Archive to AI Memory extension

This unpacked Chromium extension saves the current conversation to AI Memory.
It locally converts rendered messages into canonical transcript JSON; it does
not prompt the model for JSON and does not use a platform share/link feature.

## Installation

1. Start AI Memory:

   ```bash
   python3 app/ai_memory.py init
   python3 app/ai_memory.py serve --host 127.0.0.1 --port 8765
   ```

2. Open `chrome://extensions`, `edge://extensions` or
   `brave://extensions`.
3. Enable **Developer mode**.
4. Choose **Load unpacked** and select this `extension/` directory.
5. Pin **Archive to AI Memory** if your browser supports pinned actions.

## Server URL

Open the popup and choose **Server settings**. The field is labelled
**Server URL** and its placeholder is `SERVER URL`.

Leave it empty for the default server on this computer, or enter a private
Pi/LAN/Tailscale address. Settings are stored only in local extension
storage. The extension requests permission for the configured origin when
you save. Prefer HTTPS through a private tunnel/VPN for non-local servers;
plain HTTP to a remote address can expose captures in transit.

## Capture behaviour

1. Open a supported chat page.
2. Click the extension.
3. Click **Archive this page**.

Selected text is captured first when present. Otherwise the extension tries
recognised chat-message containers and then visible page text. Mistral uses
`[data-message-author-role]`, `.select-text` for user content when present,
and `[data-message-part-type="answer"]` for assistant answers when present.
Visible tool/activity blocks are preserved per message as `tools`.
