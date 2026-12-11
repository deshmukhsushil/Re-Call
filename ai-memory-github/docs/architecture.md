# Architecture

AI Memory has three parts:

1. **Browser extension** — reads rendered chat messages after an explicit user
   click and builds canonical transcript JSON locally.
2. **Local server** — a standard-library Python HTTP server and CLI. It
   validates captures, canonicalises transcripts, hashes them, deduplicates,
   and indexes them for search.
3. **Local storage** — SQLite plus Markdown artefacts under the data directory
   (`data/` by default, or `$AI_MEMORY_HOME`).

## Canonical transcript

The extension does not ask the model to generate JSON. It converts rendered
DOM messages into a lean canonical object:

```json
{
  "schema_version": 2,
  "messages": [
    {
      "sequence": 1,
      "role": "user",
      "content": "Question text"
    },
    {
      "sequence": 2,
      "role": "assistant",
      "content": "Answer text",
      "tools": [{"name": "web_search", "detail": "Visible tool detail"}]
    }
  ]
}
```

The server stores this JSON in the `transcript_json` column. A SHA-256
`transcript_hash` over the canonical messages supports integrity checks and
duplicate detection. Summary text and decisions remain separate fields/tables
for orientation; they do not replace the transcript.

## Storage

SQLite stores conversations, indexed messages, decisions and tags. Markdown
copies of summaries/raw captures are written under the data directory so the
archive remains inspectable without the web UI. Full-text search uses SQLite
FTS5.

## Capture fidelity

DOM extraction captures the conversation content rendered in the browser at
capture time. It is not necessarily the platform’s hidden internal export and
may miss unloaded virtualised messages, hidden tool state, or original
attachment files. The stored JSON is exact for the extracted messages.
