# macOS deployment (manual service)

The current public beta uses the manual command-based server. From the
repository root:

```bash
python3 app/ai_memory.py init
python3 app/ai_memory.py serve --host 127.0.0.1 --port 8765
```

Keep the terminal running while you use the archive. Open the local URL and
unlock it once in your browser profile.

Data defaults to `data/` in the repository, or `$AI_MEMORY_HOME` if set.
Back up that directory privately; it contains your archive and API token.
