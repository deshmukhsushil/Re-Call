# Security model

AI Memory is intended for single-user, private use.

## Boundaries

- The Python server refuses non-loopback bind addresses.
- Browser pages require a local session cookie after unlocking.
- Same-origin browser writes require the session cookie; manual form posts
  also require a CSRF token.
- Cross-origin API callers need the per-install token stored as `.api-token`
  in the data directory.
- The extension token endpoint requires an extension/browser-login client
  header and does not return CORS headers for ordinary websites.
- Unexpected `Host` headers are rejected to reduce DNS-rebinding risk.
- HTML responses include CSP and other hardening headers; archive contents
  are rendered escaped.

## Data protection

- Data files are created with private permissions where the platform supports
  them.
- Treat the data directory, database, Markdown artefacts, audio and token as
  sensitive. Encrypt backups.
- Captured chat/web text is untrusted data. It may contain misleading content
  or prompt-injection text aimed at a future AI session.
- Browser speech recognition, if used in the web UI, may involve the browser
  vendor’s speech service. Use the recording fallback with local transcription
  if that is unacceptable.

## Remote/Pi use

Do not expose the server directly to the public internet. For a Pi on a LAN or
accessed remotely, prefer a private VPN/overlay such as Tailscale and HTTPS
where available. Plain HTTP to a remote/non-loopback address can expose
captures in transit.

## Known limitations

- Same-user local processes are inside the trust boundary.
- Data at rest is plaintext unless you protect the volume/backup.
- There is no multi-user account system or rate limiting in the beta server.
