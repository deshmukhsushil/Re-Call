# Contributing

Contributions are welcome under the PolyForm Noncommercial License 1.0.0 in
this repository. Commercial use of this code or derivatives requires a
separate license from the licensor.

## Development setup

```bash
python3 app/ai_memory.py init
python3 app/ai_memory.py serve --host 127.0.0.1 --port 8765
```

Run tests with:

```bash
python3 -m unittest discover -s tests -v
node --check extension/popup.js
node --check extension/options.js
```

## Guidelines

- Do not commit runtime data, databases, tokens, logs or private transcripts.
- Use synthetic fixtures/examples only; redact real conversations.
- Keep site adapters small and local to the extension extractor.
- Preserve the canonical transcript schema unless a schema/version change is
  intentional and tested.
- Prefer standard-library Python if you can; this project aims to stay easy
  to run without a build step.
