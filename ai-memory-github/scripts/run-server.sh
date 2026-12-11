#!/bin/sh
# Manual helper for local runs. For unattended/Pi deployment, run the same
# command under your init system or container runtime with restart enabled.

set -eu

cd "$(dirname "$0")/.."
exec python3 app/ai_memory.py serve --host 127.0.0.1 --port 8765
