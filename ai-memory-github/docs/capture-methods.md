# Capture methods

## Browser extension (recommended)

The Chromium extension reads rendered messages locally after you click
**Archive this page**. It supports recognised chat containers with
site-specific adapters, selected text, and a visible-page fallback.

Mistral handling:

- message elements: `[data-message-author-role]`
- user content: `.select-text` when present
- assistant content: `[data-message-part-type="answer"]` when present
- tools: visible non-answer message parts and tool/activity blocks

Tool information is stored per message as `tools: [{name, detail}]`, using only
labels/details visible in the rendered page.

## Clipboard and voice

The web archive page can capture clipboard text with one click after copying
text in another app. Voice instructions use browser speech recognition where
available, with a recording fallback that saves pending audio locally.

## API

Tools that can send HTTP requests can use `POST /api/archive` with a canonical
transcript. See `examples/sample-transcript.json`.
