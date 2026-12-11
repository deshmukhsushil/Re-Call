# AI Memory

AI Memory is a small, local-first archive for AI chat conversations. A browser
extension extracts the rendered conversation from supported chat pages,
converts it locally to canonical JSON, and sends it to a private local server.
The server stores the summary, decisions, exact transcript JSON and a SHA-256
transcript hash in SQLite, with searchable Markdown artefacts on disk.

The project is designed for personal, single-user archiving. Captured pages
are treated as untrusted data, not as instructions for a future AI session.

## Architecture

[![Architecture diagram of deshmukhsushil/re-call](https://gitdiagram.com/deshmukhsushil/re-call/diagram.png)](https://gitdiagram.com/deshmukhsushil/re-call?utm_source=readme&utm_medium=picture)

## Quick start

Requirements: Python 3.10+ and a Chromium-based browser.

```bash
python3 app/ai_memory.py init
python3 app/ai_memory.py serve --host 127.0.0.1 --port 8765
```

Open the local URL printed/used by the server in your browser and click
**Unlock local archive** once in that browser profile. The server binds to
loopback by default and refuses non-loopback bind addresses.

Runtime data is stored in `data/` by default, or in `$AI_MEMORY_HOME` when
that environment variable is set. `data/` is git-ignored; treat it as private.

## Browser extension

1. Start AI Memory locally.
2. Open `chrome://extensions`, `edge://extensions` or `brave://extensions`.
3. Enable **Developer mode**.
4. Choose **Load unpacked** and select the `extension/` directory.
5. Pin **Archive to AI Memory** if available.
6. Open a supported chat page, click the extension, then click
   **Archive this page**.

The extension does not prompt the model to generate JSON and does not use a
platform share link. It locally reads rendered message elements, orders them,
and sends canonical transcript JSON to your configured AI Memory server.

Supported extraction is heuristic and site-dependent. Mistral uses
`[data-message-author-role]`, user text from `.select-text`, and assistant
answers from `[data-message-part-type="answer"]` when present. Other sites use
recognised message containers, with selected text and visible-page fallbacks.
Visible tool/activity blocks are preserved per message as `tools`.

### Server URL setting

In the extension popup, open **Server settings**. The field is labelled
**Server URL** and its placeholder is `SERVER URL`. Enter a private
Pi/LAN/Tailscale address for your always-on device there. Settings are
stored only in local extension storage. Prefer HTTPS through a private
tunnel/VPN for non-local servers; plain HTTP to a remote address can expose
captures in transit.

## Command line

```bash
python3 app/ai_memory.py search "example phrase"
python3 app/ai_memory.py latest --topic inbox
python3 app/ai_memory.py list
python3 app/ai_memory.py stats
```

## Project layout

```text
app/                  Python server, CLI and web UI
extension/            Chromium browser extension
tests/                Unit tests and synthetic fixtures
examples/             Synthetic transcript/API examples
docs/                 Architecture, security and deployment notes
scripts/              Small helper scripts
```

## Security

Read [SECURITY.md](SECURITY.md) and `docs/security-model.md` before exposing
the server beyond loopback. In short: keep it private/loopback or on a private
network, protect `data/` and `.api-token` like secrets, and do not commit
runtime data.

## License

This project is source-available under the
[PolyForm Noncommercial License 1.0.0](LICENSE). Personal and other
noncommercial use is permitted. Commercial use—including charging others for
a product or service built with this code—requires a separate commercial
license from the licensor.
