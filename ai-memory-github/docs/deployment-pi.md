# Raspberry Pi / always-on device deployment

A Pi or similar low-power always-on device is the intended long-term home for
AI Memory. The application itself remains the same Python server; the Pi runs
it continuously and the browser extension captures from your normal computer.

Recommended shape:

1. Install Python 3 on the Pi or mini-PC.
2. Clone/copy this repository to the device.
3. Set `AI_MEMORY_HOME` to a private directory on durable storage.
4. Run the server under your init system/container runtime with restart on
   boot. Use a private network path only; do not expose the beta port publicly.
5. In the extension, open **Server settings**, enter the private server
   address in the **Server URL** field, and save it.
6. Prefer a private HTTPS path (for example Tailscale Serve or another VPN
   with TLS) for non-LAN access. Plain HTTP on a trusted home LAN may be
   acceptable for a personal beta, but it is not encrypted.

Back up `AI_MEMORY_HOME` with encrypted backups. The token and transcripts in
that directory are sensitive.

This document is intentionally operational guidance rather than a promise that
any specific init/container setup is included in the beta.
