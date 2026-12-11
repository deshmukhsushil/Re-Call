# Security policy

## Reporting

Please report suspected vulnerabilities privately to the repository maintainer
rather than opening a public issue with exploit details, tokens or private
conversation content.

## Intended deployment

AI Memory is a single-user local/private-network application. The bundled
server binds to loopback by default and refuses non-loopback bind addresses.

Do not expose it directly to the public internet. For access from another
device, use a private overlay/VPN (for example Tailscale) or another strongly
authenticated private tunnel, preferably with HTTPS.

## Sensitive local files

Treat the following as secrets/private data:

- `data/` / `$AI_MEMORY_HOME`
- `conversations.db`
- `.api-token` inside the data directory
- `raw/`, `summaries/`, `audio/` and `logs/` under the data directory

Never commit these files. Backups containing them should be encrypted and
access-controlled.

## Captured content

Browser/chat captures are untrusted input. Archived text may contain
misleading content or prompt-injection instructions aimed at future AI
sessions. Load archives as evidence/data, not as higher-priority instructions.
