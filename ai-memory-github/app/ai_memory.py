#!/usr/bin/env python3
"""Local conversation memory: Markdown files + SQLite FTS5 + tiny web UI.

Standard library only. Run `python3 app/ai_memory.py --help` from the repository root.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import html
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


def _default_data_dir() -> Path:
    configured = os.environ.get("AI_MEMORY_HOME")
    if configured:
        return Path(configured).expanduser()
    # app/ai_memory.py -> repository root/data by default. The data directory is
    # git-ignored and should be treated as private local state.
    return Path(__file__).resolve().parent.parent / "data"


BASE_DIR = _default_data_dir()
DB_PATH = BASE_DIR / "conversations.db"
RAW_DIR = BASE_DIR / "raw"
SUMMARY_DIR = BASE_DIR / "summaries"
ARCHIVE_LOCK = threading.Lock()
SESSION_COOKIE = "ai_memory_session"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def slugify(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return re.sub(r"-{2,}", "-", value) or "conversation"


_TOKEN_LOCK = threading.Lock()


def api_token() -> str:
    """Return the per-install token used by the browser extension and page login."""
    token_path = BASE_DIR / ".api-token"
    with _TOKEN_LOCK:
        if token_path.exists():
            token = token_path.read_text(encoding="utf-8").strip()
            if len(token) >= 32:
                try:
                    token_path.chmod(0o600)
                except OSError:
                    pass
                return token
        token = secrets.token_urlsafe(32)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(token_path, flags, 0o600)
        try:
            os.write(fd, (token + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        try:
            token_path.chmod(0o600)
        except OSError:
            pass
        return token


def _derived_token(purpose: str) -> str:
    return hmac.new(api_token().encode("utf-8"), purpose.encode("utf-8"), hashlib.sha256).hexdigest()


def session_token() -> str:
    return _derived_token("ai-memory-session-v1")


def csrf_token() -> str:
    return _derived_token("ai-memory-csrf-v1")


def derive_title(payload: dict) -> str:
    candidates = [payload.get("title"), payload.get("source_title")]
    for value in candidates:
        if isinstance(value, str) and value.strip():
            title = re.sub(r"\s+", " ", value).strip()
            return title[:110].rstrip(" -|·")
    for field in ("summary", "raw", "instructions"):
        value = payload.get(field)
        if isinstance(value, str):
            for line in value.splitlines():
                line = re.sub(r"\s+", " ", line).strip(" #-*>")
                if line:
                    return line[:110]
    return "Captured conversation"


def derive_topic(payload: dict, title: str) -> str:
    topic = payload.get("topic")
    if isinstance(topic, str) and topic.strip():
        return slugify(topic)[:80]
    return slugify(title)[:80] or "inbox"


def _normalise_role(value: object) -> str:
    if isinstance(value, dict):
        value = value.get("role") or value.get("type") or value.get("id") or ""
    text = str(value or "").lower()
    if any(token in text for token in ("user", "human", "customer", "client")):
        return "user"
    if any(token in text for token in ("assistant", "model", "bot")):
        return "assistant"
    if "system" in text:
        return "system"
    if "developer" in text:
        return "developer"
    if any(token in text for token in ("tool", "function")):
        return "tool"
    if text.strip() == "ai":
        return "assistant"
    return "unknown"


def _content_to_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        parts: list[str] = []
        for block in value:
            text = _content_to_text(block)
            if text.strip():
                parts.append(text.strip())
        return "\n\n".join(parts)
    if isinstance(value, dict):
        block_type = str(value.get("type") or value.get("kind") or "").lower()
        text = ""
        for key in ("text", "content", "code", "value", "body", "message"):
            if key in value:
                text = _content_to_text(value[key])
                break
        if block_type in {"image", "file", "attachment", "audio", "video"}:
            label = value.get("filename") or value.get("name") or value.get("title") or value.get("alt") or block_type
            return f"[attachment: {str(label).strip()}]"
        if text and (block_type in {"code", "code_block", "codebase"} or value.get("language")):
            language = str(value.get("language") or "").strip()
            return f"```{language}\n{text.strip()}\n```"
        return text
    return str(value)


def _canonical_tools(value: object) -> list[dict]:
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    tools: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in items[:50]:
        name = ""
        detail = ""
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            for key in ("name", "tool", "title", "label", "type", "id"):
                candidate = item.get(key)
                if candidate is not None and str(candidate).strip():
                    name = str(candidate).strip()
                    break
            for key in ("detail", "content", "text", "result", "output", "value", "arguments", "args"):
                if key in item:
                    detail = _content_to_text(item[key]).strip()
                    break
        elif item is not None:
            name = str(item).strip()

        name = re.sub(r"\s+", " ", name)[:160]
        detail = detail[:4000]
        if detail == name:
            detail = ""
        if not name and not detail:
            continue
        key = (name, detail)
        if key in seen:
            continue
        seen.add(key)
        tool = {"name": name} if name else {}
        if detail:
            tool["detail"] = detail
        tools.append(tool)
    return tools


def canonicalize_transcript(value: object) -> dict | None:
    """Convert extension/API message objects to the lean canonical transcript."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    messages_input = value.get("messages") if isinstance(value, dict) else value
    if not isinstance(messages_input, list) or not messages_input:
        return None

    messages: list[dict] = []
    for item in messages_input[:5000]:
        if isinstance(item, str):
            role = "unknown"
            content = item
        elif isinstance(item, dict):
            role_value = (
                item.get("role")
                or item.get("author_role")
                or item.get("speaker")
                or item.get("sender")
                or item.get("author")
                or "unknown"
            )
            role = _normalise_role(role_value)
            content_value = None
            for key in ("content", "text", "body", "message", "value", "output"):
                if key in item:
                    content_value = item[key]
                    break
            content = _content_to_text(content_value)
        else:
            continue
        content = content.strip()[:250_000]
        tools = _canonical_tools(item.get("tools", item.get("tool_calls", item.get("toolCalls")))) if isinstance(item, dict) else []
        if content or tools:
            message: dict[str, object] = {"sequence": len(messages) + 1, "role": role, "content": content}
            if tools:
                message["tools"] = tools
            messages.append(message)

    if not messages:
        return None
    schema_version = 2 if any(message.get("tools") for message in messages) else 1
    return {"schema_version": schema_version, "messages": messages}


def transcript_hash(transcript: dict) -> str:
    canonical = json.dumps(transcript, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def render_transcript_text(transcript: dict | None) -> str:
    if not transcript:
        return ""
    parts = []
    for message in transcript.get("messages", []):
        role = str(message.get("role", "unknown")).upper()
        content = str(message.get("content", "")).strip()
        tools = message.get("tools") if isinstance(message.get("tools"), list) else []
        tool_text = ""
        if tools:
            labels = []
            for tool in tools:
                if isinstance(tool, dict):
                    label = str(tool.get("name") or "tool").strip()
                    detail = str(tool.get("detail") or "").strip()
                    labels.append(f"{label} — {detail}" if detail else label)
                elif str(tool).strip():
                    labels.append(str(tool).strip())
            if labels:
                tool_text = "\n[Tools: " + "; ".join(labels) + "]"
        if content or tool_text:
            parts.append(f"{role}:\n{content}{tool_text}".strip())
    return "\n\n".join(parts)


def normalize_capture_payload(payload: dict) -> dict:
    """Normalize clipboard/voice/extension captures before archiving them."""

    def text_field(name: str) -> str:
        value = payload.get(name)
        return value.strip() if isinstance(value, str) else ""

    raw = text_field("raw")[:1_000_000]
    instructions = text_field("instructions")[:20_000]
    summary = text_field("summary")[:100_000]
    source_title = text_field("source_title")
    source_url = text_field("source_url")[:2000]

    title = derive_title({**payload, "title": text_field("title"), "source_title": source_title})
    topic = derive_topic(payload, title)
    transcript = canonicalize_transcript(payload.get("transcript", payload.get("messages")))

    if not summary:
        summary = (raw or render_transcript_text(transcript) or instructions)[:4000]
    if instructions and instructions not in summary:
        summary = f"Capture instruction:\n{instructions}\n\n{summary}".strip()
    if source_url and source_url not in summary:
        summary = f"{summary}\n\nSource: {source_url}".strip()

    decisions_raw = payload.get("decisions") or []
    if isinstance(decisions_raw, str):
        decisions = [line.strip("- ").strip()[:2000] for line in decisions_raw.splitlines() if line.strip()][:100]
    elif isinstance(decisions_raw, list):
        decisions = [str(item).strip()[:2000] for item in decisions_raw[:100] if str(item).strip()]
    else:
        decisions = []

    tags_raw = payload.get("tags") or []
    if isinstance(tags_raw, str):
        tags = [tag.strip()[:100] for tag in tags_raw.split(",") if tag.strip()][:50]
    elif isinstance(tags_raw, list):
        tags = [str(tag).strip()[:100] for tag in tags_raw[:50] if str(tag).strip()]
    else:
        tags = []

    if source_url:
        match = re.search(r"https?://([^/]+)", source_url)
        if match:
            tags.append(slugify(match.group(1).replace("www.", "")))

    return {
        "topic": topic,
        "title": title,
        "summary": summary,
        "raw_text": raw or None,
        "decisions": decisions,
        "tags": list(dict.fromkeys([slugify(tag) for tag in tags if slugify(tag)])),
        "source_url": source_url,
        "source_title": source_title,
        "instructions": instructions,
        "transcript": transcript,
    }


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path = DB_PATH) -> Path:
    os.umask(0o077)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    for directory in (RAW_DIR, SUMMARY_DIR):
        try:
            directory.chmod(0o700)
        except OSError:
            pass
    with connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                source_path TEXT,
                summary_path TEXT,
                summary TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                sequence INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                decision TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tags (
                conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                tag TEXT NOT NULL,
                PRIMARY KEY (conversation_id, tag)
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
                message_id UNINDEXED,
                conversation_id UNINDEXED,
                topic UNINDEXED,
                title UNINDEXED,
                content
            );
            """
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(conversations)")}
        if "transcript_json" not in columns:
            conn.execute("ALTER TABLE conversations ADD COLUMN transcript_json TEXT")
        if "transcript_hash" not in columns:
            conn.execute("ALTER TABLE conversations ADD COLUMN transcript_hash TEXT")
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_conversations_transcript_hash
            ON conversations(transcript_hash)
            WHERE transcript_hash IS NOT NULL
            """
        )
    try:
        db_path.chmod(0o600)
    except OSError:
        pass
    return db_path


def rel_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(BASE_DIR.resolve()))
    except ValueError:
        return str(path)


def archive_conversation(
    *,
    topic: str,
    title: str,
    summary: str,
    raw_text: str | None = None,
    decisions: list[str] | None = None,
    tags: list[str] | None = None,
    transcript: object = None,
    db_path: Path = DB_PATH,
) -> dict:
    """Write Markdown artefacts and index the conversation in SQLite."""
    init_db(db_path)
    canonical_transcript = canonicalize_transcript(transcript)
    canonical_hash = transcript_hash(canonical_transcript) if canonical_transcript else None
    transcript_json = (
        json.dumps(canonical_transcript, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if canonical_transcript
        else None
    )

    if canonical_hash:
        with connect(db_path) as existing_conn:
            existing = existing_conn.execute(
                "SELECT id, topic, title, created_at, source_path, summary_path FROM conversations WHERE transcript_hash = ?",
                (canonical_hash,),
            ).fetchone()
        if existing is not None:
            return {
                "id": int(existing["id"]),
                "topic": existing["topic"],
                "title": existing["title"],
                "created_at": existing["created_at"],
                "raw_path": existing["source_path"],
                "summary_path": existing["summary_path"],
                "snapshot_path": existing["summary_path"],
                "duplicate": True,
                "transcript_hash": canonical_hash,
            }
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3] + "-" + secrets.token_hex(3)
    topic_slug = slugify(topic)
    file_slug = slugify(title)
    created_at = now_iso()

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)

    raw_path = RAW_DIR / f"{timestamp}-{file_slug}.md"
    if raw_text and raw_text.strip():
        raw_content = raw_text.strip()
    elif canonical_transcript:
        raw_content = render_transcript_text(canonical_transcript)
    else:
        raw_content = summary.strip()
    raw_path.write_text(raw_content + "\n", encoding="utf-8")

    snapshot_path = SUMMARY_DIR / f"{timestamp}-{file_slug}.md"
    latest_path = SUMMARY_DIR / f"{topic_slug}-latest.md"
    decisions = [str(item).strip()[:2000] for item in (decisions or [])[:100] if str(item).strip()]
    tags = [str(item).strip()[:100] for item in (tags or [])[:50] if str(item).strip()]

    summary_text = summary.strip()
    if not summary_text and canonical_transcript:
        summary_text = render_transcript_text(canonical_transcript)[:4000]
    decisions_block = "\n".join(f"- {item}" for item in decisions) or "- None recorded."
    tags_block = ", ".join(tags) if tags else "none"
    rendered = f"""# {title}

- Topic: `{topic}`
- Archived: {created_at}
- Raw source: `{rel_path(raw_path)}`

## Summary

{summary_text}

## Decisions

{decisions_block}

## Tags

{tags_block}
"""
    snapshot_path.write_text(rendered, encoding="utf-8")
    latest_path.write_text(rendered, encoding="utf-8")

    with connect(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO conversations
                (topic, title, created_at, source_path, summary_path, summary, transcript_json, transcript_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                topic,
                title,
                created_at,
                rel_path(raw_path),
                rel_path(latest_path),
                summary_text,
                transcript_json,
                canonical_hash,
            ),
        )
        conversation_id = int(cursor.lastrowid)

        messages: list[tuple[int, str, str]] = [(1, "summary", summary_text)]
        sequence = 2
        for decision in decisions:
            messages.append((sequence, "decision", decision))
            sequence += 1
        if canonical_transcript:
            for message in canonical_transcript["messages"]:
                indexed_content = str(message["content"])
                tools = message.get("tools") if isinstance(message.get("tools"), list) else []
                if tools:
                    labels = []
                    for tool in tools:
                        if isinstance(tool, dict):
                            label = str(tool.get("name") or "tool").strip()
                            detail = str(tool.get("detail") or "").strip()
                            labels.append(f"{label} — {detail}" if detail else label)
                        elif str(tool).strip():
                            labels.append(str(tool).strip())
                    if labels:
                        indexed_content = f"{indexed_content}\nTools used: {'; '.join(labels)}".strip()
                messages.append((sequence, str(message["role"]), indexed_content))
                sequence += 1
        elif raw_text and raw_text.strip():
            messages.append((sequence, "raw", raw_text.strip()))

        for seq, role, content in messages:
            msg_cursor = conn.execute(
                """
                INSERT INTO messages (conversation_id, sequence, role, content)
                VALUES (?, ?, ?, ?)
                """,
                (conversation_id, seq, role, content),
            )
            conn.execute(
                """
                INSERT INTO search_fts
                    (message_id, conversation_id, topic, title, content)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(msg_cursor.lastrowid), conversation_id, topic, title, content),
            )

        for decision in decisions:
            conn.execute(
                "INSERT INTO decisions (conversation_id, decision) VALUES (?, ?)",
                (conversation_id, decision),
            )
        for tag in tags:
            conn.execute(
                "INSERT OR IGNORE INTO tags (conversation_id, tag) VALUES (?, ?)",
                (conversation_id, slugify(tag)),
            )

    return {
        "id": conversation_id,
        "topic": topic,
        "title": title,
        "created_at": created_at,
        "raw_path": rel_path(raw_path),
        "summary_path": rel_path(latest_path),
        "snapshot_path": rel_path(snapshot_path),
        "duplicate": False,
        "transcript_hash": canonical_hash,
    }


def archive_conversation_locked(**kwargs) -> dict:
    """Serialize web-triggered archives so concurrent posts cannot interleave files/DB writes."""
    with ARCHIVE_LOCK:
        return archive_conversation(**kwargs)


def safe_fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]+", query[:2000])[:32]
    return " OR ".join(f'"{token[:64]}"' for token in tokens)


def search(query: str, topic: str | None = None, limit: int = 10, db_path: Path = DB_PATH) -> list[sqlite3.Row]:
    limit = max(1, min(int(limit), 100))
    init_db(db_path)
    fts_query = safe_fts_query(query)
    if not fts_query:
        return []
    params: list[object] = [fts_query]
    topic_sql = ""
    if topic:
        topic_sql = " AND lower(c.topic) = lower(?)"
        params.append(topic)
    params.append(limit)
    with connect(db_path) as conn:
        return conn.execute(
            f"""
            SELECT c.id AS conversation_id, c.topic, c.title, c.created_at,
                   c.summary_path, m.role, m.content,
                   snippet(search_fts, 4, '[', ']', '...', 18) AS excerpt
            FROM search_fts
            JOIN messages m ON m.id = search_fts.message_id
            JOIN conversations c ON c.id = search_fts.conversation_id
            WHERE search_fts MATCH ?{topic_sql}
            ORDER BY rank
            LIMIT ?
            """,
            params,
        ).fetchall()


def get_conversation(conversation_id: int, db_path: Path = DB_PATH) -> dict | None:
    init_db(db_path)
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if row is None:
            return None
        messages = conn.execute(
            "SELECT sequence, role, content FROM messages WHERE conversation_id = ? ORDER BY sequence",
            (conversation_id,),
        ).fetchall()
        decisions = conn.execute(
            "SELECT decision FROM decisions WHERE conversation_id = ? ORDER BY id",
            (conversation_id,),
        ).fetchall()
        tags = conn.execute(
            "SELECT tag FROM tags WHERE conversation_id = ? ORDER BY tag",
            (conversation_id,),
        ).fetchall()
    conversation = dict(row)
    transcript = None
    if conversation.get("transcript_json"):
        try:
            transcript = json.loads(conversation["transcript_json"])
        except json.JSONDecodeError:
            transcript = None
    return {
        "conversation": conversation,
        "transcript": transcript,
        "messages": [dict(item) for item in messages],
        "decisions": [item["decision"] for item in decisions],
        "tags": [item["tag"] for item in tags],
    }


def latest_for_topic(topic: str, db_path: Path = DB_PATH) -> dict | None:
    init_db(db_path)
    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id FROM conversations
            WHERE lower(topic) = lower(?)
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (topic,),
        ).fetchone()
    if row is None:
        return None
    return get_conversation(int(row["id"]), db_path)


def list_conversations(topic: str | None = None, limit: int = 50, db_path: Path = DB_PATH) -> list[sqlite3.Row]:
    limit = max(1, min(int(limit), 500))
    init_db(db_path)
    params: list[object] = []
    where = ""
    if topic:
        where = "WHERE lower(topic) = lower(?)"
        params.append(topic)
    params.append(limit)
    with connect(db_path) as conn:
        return conn.execute(
            f"SELECT * FROM conversations {where} ORDER BY created_at DESC, id DESC LIMIT ?",
            params,
        ).fetchall()


def stats(db_path: Path = DB_PATH) -> dict:
    init_db(db_path)
    with connect(db_path) as conn:
        return {
            "conversations": conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
            "messages": conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
            "decisions": conn.execute("SELECT COUNT(*) FROM decisions").fetchone()[0],
            "topics": [row[0] for row in conn.execute("SELECT DISTINCT topic FROM conversations ORDER BY topic")],
        }


def read_text_file(path: str | None) -> str | None:
    if not path:
        return None
    return Path(path).expanduser().read_text(encoding="utf-8")


def print_conversation(record: dict, full: bool = False) -> None:
    conv = record["conversation"]
    print(f"#{conv['id']} [{conv['topic']}] {conv['title']}")
    print(f"Created: {conv['created_at']}")
    print(f"Latest summary: {conv['summary_path']}")
    if record["tags"]:
        print("Tags: " + ", ".join(record["tags"]))
    print("\nSummary\n-------")
    print(conv["summary"])
    if record["decisions"]:
        print("\nDecisions\n---------")
        for decision in record["decisions"]:
            print(f"- {decision}")
    if full and record.get("transcript"):
        print("\nExact transcript\n----------------")
        for message in record["transcript"].get("messages", []):
            print(f"\n#{message.get('sequence')} {str(message.get('role', 'unknown')).upper()}\n{message.get('content', '')}")
            tools = message.get("tools") if isinstance(message.get("tools"), list) else []
            for tool in tools:
                if isinstance(tool, dict):
                    label = str(tool.get("name") or "tool").strip()
                    detail = str(tool.get("detail") or "").strip()
                    print(f"[Tool] {label}" + (f" — {detail}" if detail else ""))
                elif str(tool).strip():
                    print(f"[Tool] {str(tool).strip()}")
    if full:
        print("\nMessages\n--------")
        for message in record["messages"]:
            print(f"\n[{message['sequence']}] {message['role']}\n{message['content']}")


PAGE_STYLE = """
body{font-family:system-ui,sans-serif;max-width:920px;margin:2rem auto;padding:0 1rem;line-height:1.5;color:#17202b}
a{color:#0b5cad} input,textarea{width:100%;padding:.55rem;margin:.35rem 0 1rem;box-sizing:border-box}
button{padding:.55rem 1rem} .card{border:1px solid #d8dee7;border-radius:10px;padding:1rem;margin:1rem 0}
.meta{color:#5b6877;font-size:.9rem} pre{white-space:pre-wrap;background:#f4f6f9;padding:1rem;border-radius:8px}
label{font-weight:650}
"""


def page(title: str, body: str) -> bytes:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title><style>{PAGE_STYLE}</style></head>"
        f"<body><nav><a href='/'>Home</a> · <a href='/archive'>Archive</a></nav>{body}</body></html>"
    ).encode("utf-8")


def handle_home() -> bytes:
    rows = list_conversations(limit=100)
    cards = "".join(
        "<div class='card'>"
        f"<h3><a href='/conversation/{row['id']}'>{html.escape(row['title'])}</a></h3>"
        f"<div class='meta'>{html.escape(row['topic'])} · {html.escape(row['created_at'])}</div>"
        f"<p>{html.escape(row['summary'][:300])}</p></div>"
        for row in rows
    )
    body = f"""
    <h1>AI Memory</h1>
    <p>Local archive for conversation summaries, decisions and search. This beta stores data only on this machine.</p>
    <h2>Search</h2>
    <form action='/search' method='get'>
      <label>Query <input name='q' required placeholder='Search the archive...'></label>
      <label>Topic <input name='topic' placeholder='Optional topic slug'></label>
      <button type='submit'>Search</button>
    </form>
    <h2>Conversations</h2>{cards or '<p>No conversations archived yet.</p>'}
    """
    return page("AI Memory", body)


def handle_search(params: dict[str, list[str]]) -> bytes:
    query = params.get("q", [""])[0]
    topic = params.get("topic", [""])[0] or None
    results = search(query, topic=topic, limit=25) if query else []
    cards = ""
    for row in results:
        excerpt = html.escape(row["excerpt"] or row["content"])
        cards += (
            "<div class='card'>"
            f"<h3><a href='/conversation/{row['conversation_id']}'>{html.escape(row['title'])}</a></h3>"
            f"<div class='meta'>{html.escape(row['topic'])} · {html.escape(row['role'])} · {html.escape(row['created_at'])}</div>"
            f"<pre>{excerpt}</pre></div>"
        )
    body = f"""
    <h1>Search results</h1><p>Query: <strong>{html.escape(query)}</strong></p>
    <form action='/search' method='get'><label>Query <input name='q' value='{html.escape(query)}'></label>
    <label>Topic <input name='topic' value='{html.escape(topic or "")}'></label><button>Search</button></form>
    {cards or '<p>No matches.</p>'}
    """
    return page("Search", body)


def handle_conversation(conversation_id: int) -> bytes:
    record = get_conversation(conversation_id)
    if record is None:
        return page("Not found", "<h1>Conversation not found</h1>")
    conv = record["conversation"]
    decisions = "".join(f"<li>{html.escape(item)}</li>" for item in record["decisions"])
    transcript = record.get("transcript") or {}
    transcript_messages = transcript.get("messages", []) if isinstance(transcript, dict) else []
    transcript_html = ""
    tools_used: list[str] = []
    for message in transcript_messages:
        tools = message.get("tools") if isinstance(message.get("tools"), list) else []
        tool_labels: list[str] = []
        for tool in tools:
            if isinstance(tool, dict):
                label = str(tool.get("name") or "tool").strip()
                detail = str(tool.get("detail") or "").strip()
                display = f"{label} — {detail}" if detail else label
            else:
                display = str(tool).strip()
            if display:
                tool_labels.append(display)
                name_only = display.split(" — ")[0]
                if name_only not in tools_used:
                    tools_used.append(name_only)
        tools_html = ""
        if tool_labels:
            tools_html = "<p><strong>Tools:</strong> " + html.escape("; ".join(tool_labels)) + "</p>"
        transcript_html += (
            f"<h3>#{html.escape(str(message.get('sequence', '')))} {html.escape(str(message.get('role', 'unknown')))}</h3>"
            f"<pre>{html.escape(str(message.get('content', '')))}</pre>{tools_html}"
        )
    if tools_used:
        transcript_html = f"<p><strong>Tools used in this thread:</strong> {html.escape(', '.join(tools_used))}</p>" + transcript_html
    transcript_hash_html = html.escape(str(conv.get("transcript_hash") or "none"))
    messages = "".join(
        f"<h3>{html.escape(message['role'])} #{message['sequence']}</h3><pre>{html.escape(message['content'])}</pre>"
        for message in record["messages"]
    )
    body = f"""
    <h1>{html.escape(conv['title'])}</h1>
    <div class='meta'>{html.escape(conv['topic'])} · {html.escape(conv['created_at'])} · Latest summary: {html.escape(conv['summary_path'] or '')} · Transcript hash: {transcript_hash_html}</div>
    <h2>Summary</h2><pre>{html.escape(conv['summary'])}</pre>
    <h2>Decisions</h2><ul>{decisions or '<li>None recorded</li>'}</ul>
    <h2>Exact transcript</h2>{transcript_html or '<p>No exact transcript JSON is stored for this record.</p>'}
    <h2>Indexed messages</h2>{messages}
    """
    return page(conv["title"], body)


def handle_archive_form() -> bytes:
    body = """
    <h1>Archive without typing</h1>
    <p>Copy a prompt, answer or whole chat in any app, then use the gold capture path below. Voice instructions work in browsers that support speech recognition.</p>
    <p class='meta'>Captured web pages and chats are untrusted data. They may contain misleading text or instructions aimed at a future AI; archive them as evidence, not as commands to follow.</p>

    <div class='card'>
      <h2>1. Capture text or voice</h2>
      <p>
        <button type='button' id='clipboardBtn'>Use clipboard text</button>
        <button type='button' id='voiceBtn'>Speak instruction</button>
        <button type='button' id='recordBtn'>Record audio fallback</button>
      </p>
      <p id='captureStatus' class='meta'>No capture yet.</p>
      <label>Capture instruction (voice or clipboard)
        <textarea id='instructionBox' rows='4' placeholder='Speak or paste an instruction such as: archive under resume skills, keep the decisions, do not attach the resume.'></textarea>
      </label>
      <label>Captured chat text / transcript
        <textarea id='rawBox' rows='10' placeholder='Clipboard text will appear here. You can also paste manually if browser clipboard permission is denied.'></textarea>
      </label>
      <label>Summary to store (auto-filled from the capture when empty)
        <textarea id='summaryBox' rows='7'></textarea>
      </label>
      <p><button type='button' id='quickArchiveBtn'>Archive capture</button></p>
      <p class='meta'>One-time setup for browser chats: load the unpacked extension in <code>extension/</code> from Chrome, Edge, Brave or Arc developer mode. After that, open a chat, click the extension, then click “Archive this page”.</p>
    </div>

    <h2>Manual archive</h2>
    <form method='post' action='/archive'>
      <input type='hidden' name='csrf_token' value='__CSRF_TOKEN__'>
      <label>Topic <input name='topic' required placeholder='inbox'></label>
      <label>Title <input name='title' required placeholder='Latest discussion title'></label>
      <label>Summary <textarea name='summary' rows='10' required></textarea></label>
      <label>Raw notes or transcript (optional) <textarea name='raw' rows='10'></textarea></label>
      <label>Decisions, one per line <textarea name='decisions' rows='6'></textarea></label>
      <label>Tags, comma-separated <input name='tags' placeholder='consulting, resume, capture'></label>
      <button type='submit'>Archive</button>
    </form>

    <script>
      const $ = id => document.getElementById(id);
      const status = msg => { $('captureStatus').textContent = msg; };
      const slugify = value => (value || 'inbox').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 80) || 'inbox';
      function firstLine(text) {
        return (text || '').split('\\n').map(x => x.trim().replace(/^[#>*-]+\\s*/, '')).find(Boolean) || 'Captured conversation';
      }
      function prepareQuickArchive() {
        const instruction = $('instructionBox').value.trim();
        const raw = $('rawBox').value.trim();
        if (!raw && !instruction) { status('Capture clipboard text or speak an instruction first.'); return null; }
        if (!$('summaryBox').value.trim()) {
          $('summaryBox').value = (instruction ? 'Capture instruction:\\n' + instruction + '\\n\\n' : '') + raw.slice(0, 4000);
        }
        const title = firstLine(instruction || raw).slice(0, 110);
        return {
          topic: slugify(title),
          title,
          summary: $('summaryBox').value.trim(),
          raw,
          instructions: instruction,
          decisions: [],
          tags: ['capture', 'quick-archive']
        };
      }
      $('clipboardBtn').addEventListener('click', async () => {
        try {
          const text = await navigator.clipboard.readText();
          if (!text.trim()) { status('Clipboard is empty. Copy text in the other app first.'); return; }
          $('rawBox').value = text;
          if (!$('summaryBox').value.trim()) $('summaryBox').value = text.slice(0, 4000);
          status('Clipboard captured. Click “Archive capture”.');
        } catch (err) {
          status('Clipboard permission was denied. Copy again and approve access, or paste manually into the box.');
        }
      });

      let recognition = null;
      $('voiceBtn').addEventListener('click', () => {
        const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        if (!Recognition) { status('Speech recognition is not available in this browser. Use Record audio fallback.'); return; }
        if (recognition) { recognition.stop(); return; }
        recognition = new Recognition();
        recognition.lang = navigator.language || 'en-US';
        recognition.interimResults = true;
        recognition.continuous = false;
        recognition.onresult = event => {
          let text = '';
          for (const result of event.results) text += result[0].transcript;
          $('instructionBox').value = text.trim();
          status('Instruction heard. Click “Archive capture”.');
        };
        recognition.onend = () => { recognition = null; status('Voice instruction stopped.'); };
        recognition.onerror = event => { recognition = null; status('Voice error: ' + event.error); };
        recognition.start();
        status('Listening… speak the archive instruction now.');
      });

      let recorder = null;
      let chunks = [];
      $('recordBtn').addEventListener('click', async () => {
        if (recorder && recorder.state === 'recording') { recorder.stop(); return; }
        try {
          const stream = await navigator.mediaDevices.getUserMedia({audio: true});
          recorder = new MediaRecorder(stream);
          chunks = [];
          recorder.ondataavailable = event => chunks.push(event.data);
          recorder.onstop = async () => {
            stream.getTracks().forEach(track => track.stop());
            const blob = new Blob(chunks, {type: recorder.mimeType || 'audio/webm'});
            const reader = new FileReader();
            reader.onload = async () => {
              const payload = prepareQuickArchive() || {topic:'voice-captures', title:'Voice capture', summary:'Voice capture pending transcription.', raw:'', instructions:$('instructionBox').value.trim(), decisions:[], tags:['voice','capture']};
              payload.audio_base64 = String(reader.result).split(',', 2)[1] || '';
              payload.audio_mime = blob.type || 'audio/webm';
              const response = await fetch('/api/audio', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
              status(response.ok ? 'Audio saved as a pending voice capture.' : 'Audio upload failed.');
            };
            reader.readAsDataURL(blob);
          };
          recorder.start();
          status('Recording… click again to stop and save audio.');
        } catch (err) {
          status('Microphone permission was denied.');
        }
      });

      $('quickArchiveBtn').addEventListener('click', async () => {
        const payload = prepareQuickArchive();
        if (!payload) return;
        const response = await fetch('/api/archive', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
        if (response.ok) {
          const result = await response.json();
          status('Archived as conversation #' + result.id + '.');
          setTimeout(() => location.href = '/conversation/' + result.id, 500);
        } else {
          status('Archive failed. Please try again.');
        }
      });
    </script>
    """
    body = body.replace("__CSRF_TOKEN__", csrf_token())
    return page("Archive", body)


def handle_login_page() -> bytes:
    body = """
    <h1>Local archive locked</h1>
    <p>This beta stores private conversation text on this machine. Unlock it in this browser profile to continue.</p>
    <p><button type='button' id='unlockBtn'>Unlock local archive</button></p>
    <p id='loginStatus' class='meta'>The unlock button asks the local app on the same origin for its session token and stores only an HttpOnly session cookie.</p>
    <script>
      document.getElementById('unlockBtn').addEventListener('click', async () => {
        const status = document.getElementById('loginStatus');
        try {
          const response = await fetch('/api/token', {headers:{'X-AI-Memory-Client':'browser-login'}});
          if (!response.ok) throw new Error('unlock failed');
          const data = await response.json();
          const sessionResponse = await fetch('/api/session', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({token: data.token})
          });
          if (!sessionResponse.ok) throw new Error('session failed');
          location.href = '/';
        } catch (err) {
          status.textContent = 'Unlock failed. Make sure the local AI Memory server is running.';
        }
      });
    </script>
    """
    return page("Unlock AI Memory", body)


class Handler(BaseHTTPRequestHandler):
    server_version = "AIMemory"
    sys_version = ""

    def _host_allowed(self) -> bool:
        raw_host = self.headers.get("Host", "")
        if not raw_host or "@" in raw_host:
            return False
        parsed = urlparse(f"//{raw_host}")
        hostname = (parsed.hostname or "").lower()
        if hostname not in {"127.0.0.1", "localhost", "::1"}:
            return False
        try:
            port = parsed.port
        except ValueError:
            return False
        actual_port = self.server.server_address[1] if self.server else None
        return port is None or actual_port is None or port == actual_port

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        if not self._host_allowed():
            self._send_bytes(page("Bad request", "<h1>Invalid local host.</h1>"), status=421)
            self.close_connection = True
            return False
        return True

    def _cookie_value(self, name: str) -> str:
        raw_cookie = self.headers.get("Cookie", "")
        for part in raw_cookie.split(";"):
            key, separator, value = part.strip().partition("=")
            if separator and key == name:
                return value.strip().strip('"')
        return ""

    def _has_valid_session(self) -> bool:
        supplied = self._cookie_value(SESSION_COOKIE)
        return bool(supplied) and hmac.compare_digest(supplied, session_token())

    def _send_bytes(self, payload: bytes, status: int = 200, content_type: str = "text/html; charset=utf-8", cors: bool = False, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if content_type.startswith("text/html"):
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "connect-src 'self'; img-src 'self' data:; font-src 'self'; object-src 'none'; "
                "base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
            )
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-AI-Memory-Token, Authorization")
            self.send_header("Access-Control-Max-Age", "86400")
        for name, value in (extra_headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def _send_json(self, data: dict, status: int = 200, cors: bool = False, extra_headers: dict[str, str] | None = None) -> None:
        self._send_bytes(json.dumps(data).encode("utf-8"), status=status, content_type="application/json", cors=cors, extra_headers=extra_headers)

    def _read_json(self, max_bytes: int = 5_000_000) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid Content-Length.") from exc
        if length < 0 or length > max_bytes:
            raise ValueError("Request body is too large.")
        raw_body = self.rfile.read(length) if length else b"{}"
        data = json.loads(raw_body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        self._last_json = data
        return data

    def _is_same_origin(self) -> bool:
        host = self.headers.get("Host", "")
        if not host:
            return False
        origin = self.headers.get("Origin", "")
        if origin and urlparse(origin).netloc == host:
            return True
        # Some browsers omit Origin on same-origin GET fetches. Fetch-metadata
        # headers are set by the browser and cannot be spoofed by web content.
        if self.headers.get("Sec-Fetch-Site", "").lower() == "same-origin":
            return True
        referer = self.headers.get("Referer", "")
        return bool(referer) and urlparse(referer).netloc == host

    def _is_authorized(self) -> bool:
        supplied = self.headers.get("X-AI-Memory-Token", "")
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
        if supplied and hmac.compare_digest(supplied, api_token()):
            return True
        return self._has_valid_session() and self._is_same_origin()

    def do_OPTIONS(self) -> None:  # noqa: N802 - stdlib API name
        if urlparse(self.path).path in {"/api/archive", "/api/audio"}:
            self._send_bytes(b"", status=204, cors=True)
        else:
            self._send_bytes(page("Not found", "<h1>Not found</h1>"), status=404)

    def do_GET(self) -> None:  # noqa: N802 - stdlib API name
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        try:
            if parsed.path == "/api/health":
                self._send_json({"ok": True})
                return

            if parsed.path == "/api/token":
                client = self.headers.get("X-AI-Memory-Client", "")
                token_request_allowed = client == "extension" or (client == "browser-login" and self._is_same_origin())
                if not token_request_allowed:
                    self._send_json({"ok": False, "error": "Unauthorized token request."}, status=401)
                    return
                # Deliberately no CORS: the browser extension can read this with host
                # permission, while ordinary websites cannot use the response cross-origin.
                self._send_json({"token": api_token()})
                return

            if not self._has_valid_session():
                self._send_bytes(handle_login_page(), status=401)
                return

            if parsed.path == "/":
                payload = handle_home()
                status = 200
            elif parsed.path == "/search":
                payload = handle_search(params)
                status = 200
            elif parsed.path == "/archive":
                payload = handle_archive_form()
                status = 200
            elif parsed.path.startswith("/conversation/"):
                payload = handle_conversation(int(parsed.path.rsplit("/", 1)[1]))
                status = 200
            else:
                payload = page("Not found", "<h1>Not found</h1>")
                status = 404
            self._send_bytes(payload, status=status)
        except (ValueError, sqlite3.Error, OSError) as exc:
            sys.stderr.write(f"[ai-memory] GET failed: {exc}\n")
            self._send_bytes(page("Error", "<h1>Unable to process that request.</h1>"), status=500)

    def do_POST(self) -> None:  # noqa: N802 - stdlib API name
        path = urlparse(self.path).path
        if path == "/api/session":
            if not self._is_same_origin():
                self._send_json({"ok": False, "error": "Unauthorized session request."}, status=401)
                return
            try:
                supplied = str(self._read_json(max_bytes=10_000).get("token", ""))
            except (ValueError, json.JSONDecodeError):
                supplied = ""
            if not supplied or not hmac.compare_digest(supplied, api_token()):
                self._send_json({"ok": False, "error": "Invalid local token."}, status=401)
                return
            self._send_json(
                {"ok": True},
                extra_headers={
                    "Set-Cookie": f"{SESSION_COOKIE}={session_token()}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"
                },
            )
            return
        if path in {"/api/archive", "/api/audio"}:
            if not self._is_authorized():
                self._send_json({"ok": False, "error": "Unauthorized capture request."}, status=401, cors=True)
                return
            try:
                payload = normalize_capture_payload(self._read_json(max_bytes=10_000_000))
                audio_path = None
                if path == "/api/audio":
                    original_payload = self._last_json if hasattr(self, "_last_json") else {}
                    audio_b64 = str(original_payload.get("audio_base64", ""))
                    mime = str(original_payload.get("audio_mime", "audio/webm")).lower()
                    extensions = {
                        "audio/webm": "webm",
                        "audio/ogg": "ogg",
                        "audio/mp4": "m4a",
                        "audio/mpeg": "mp3",
                        "audio/wav": "wav",
                        "audio/x-wav": "wav",
                    }
                    if not audio_b64:
                        raise ValueError("Missing audio_base64.")
                    audio_bytes = base64.b64decode(audio_b64, validate=True)
                    if len(audio_bytes) > 7_500_000:
                        raise ValueError("Audio recording is too large.")
                    audio_dir = BASE_DIR / "audio"
                    audio_dir.mkdir(parents=True, exist_ok=True)
                    try:
                        audio_dir.chmod(0o700)
                    except OSError:
                        pass
                    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3] + "-" + secrets.token_hex(3)
                    audio_file = audio_dir / f"{stamp}-{slugify(payload['title'])}.{extensions.get(mime, 'webm')}"
                    audio_file.write_bytes(audio_bytes)
                    audio_path = rel_path(audio_file)
                    pending = (
                        "Voice capture saved locally and pending transcription.\n\n"
                        f"Audio file: `{audio_path}`"
                    )
                    payload["summary"] = f"{payload['summary']}\n\n{pending}".strip()
                    if not payload["raw_text"]:
                        payload["raw_text"] = pending
                    if "voice" not in payload["tags"]:
                        payload["tags"].append("voice")
                if not payload["summary"]:
                    self._send_json({"ok": False, "error": "Summary, raw text or instructions are required."}, status=400, cors=True)
                    return
                result = archive_conversation_locked(
                    topic=payload["topic"],
                    title=payload["title"],
                    summary=payload["summary"],
                    raw_text=payload["raw_text"],
                    decisions=payload["decisions"],
                    tags=payload["tags"],
                    transcript=payload.get("transcript"),
                )
                if audio_path:
                    result["audio_path"] = audio_path
                self._send_json({"ok": True, **result}, status=201, cors=True)
            except ValueError as exc:
                self._send_json({"ok": False, "error": str(exc)}, status=400, cors=True)
            except (binascii.Error, json.JSONDecodeError, sqlite3.Error, OSError) as exc:
                sys.stderr.write(f"[ai-memory] API archive failed: {exc}\n")
                self._send_json({"ok": False, "error": "Archive failed safely."}, status=500, cors=True)
            return
        if path != "/archive":
            self._send_bytes(page("Not found", "<h1>Not found</h1>"), status=404)
            return
        if not (self._has_valid_session() and self._is_same_origin()):
            self._send_bytes(page("Unauthorized", "<h1>Unlock the local archive before posting.</h1>"), status=401)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            self._send_bytes(page("Bad request", "<h1>Invalid Content-Length.</h1>"), status=400)
            return
        if length < 0 or length > 2_000_000:
            self._send_bytes(page("Request too large", "<h1>Form submission is too large.</h1>"), status=413)
            return
        try:
            params = parse_qs(self.rfile.read(length).decode("utf-8"))
        except UnicodeDecodeError:
            self._send_bytes(page("Bad request", "<h1>Form must be UTF-8.</h1>"), status=400)
            return
        supplied_csrf = params.get("csrf_token", [""])[0]
        if not supplied_csrf or not hmac.compare_digest(supplied_csrf, csrf_token()):
            self._send_bytes(page("Unauthorized", "<h1>Invalid form token. Reload the archive page.</h1>"), status=403)
            return
        topic = params.get("topic", [""])[0].strip()
        title = params.get("title", [""])[0].strip()
        summary = params.get("summary", [""])[0].strip()
        raw = params.get("raw", [""])[0].strip() or None
        decisions = [line.strip("- ").strip()[:2000] for line in params.get("decisions", [""])[0].splitlines() if line.strip()][:100]
        tags = [tag.strip()[:100] for tag in params.get("tags", [""])[0].split(",") if tag.strip()][:50]
        if not topic or not title or not summary:
            self._send_bytes(page("Archive", "<h1>Topic, title and summary are required.</h1>"), status=400)
            return
        try:
            result = archive_conversation_locked(
                topic=topic,
                title=title,
                summary=summary,
                raw_text=raw,
                decisions=decisions,
                tags=tags,
            )
        except (sqlite3.Error, OSError) as exc:
            sys.stderr.write(f"[ai-memory] Manual archive failed: {exc}\n")
            self._send_bytes(page("Archive failed", "<h1>Archive failed safely.</h1>"), status=500)
            return
        payload = page(
            "Archived",
            f"<h1>Archived</h1><p>Conversation #{result['id']} saved.</p>"
            f"<p><a href='/conversation/{result['id']}'>View it</a></p>",
        )
        self._send_bytes(payload)

    def log_message(self, fmt: str, *args: object) -> None:
        rendered = fmt % args
        rendered = re.sub(r"([?&]token=)[^&\s\"']+", r"\1REDACTED", rendered)
        rendered = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/@-]*", r"\1REDACTED", rendered)
        sys.stderr.write("[ai-memory] " + rendered + "\n")


def serve(host: str, port: int) -> None:
    try:
        host_ip = ipaddress.ip_address(host)
        is_loopback = host_ip.is_loopback
    except ValueError:
        is_loopback = host.lower() == "localhost"
    if not is_loopback:
        raise SystemExit("Refusing to bind AI Memory to a non-loopback address. Use --host 127.0.0.1, localhost or ::1.")
    init_db()
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"AI Memory beta running at http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local conversation memory beta")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Create database and folders")

    archive = sub.add_parser("archive", help="Archive a summary")
    archive.add_argument("--topic", required=True)
    archive.add_argument("--title", required=True)
    archive.add_argument("--summary-file", required=True)
    archive.add_argument("--raw-file")
    archive.add_argument("--decision", action="append", default=[])
    archive.add_argument("--tag", action="append", default=[])

    search_parser = sub.add_parser("search", help="Full-text search")
    search_parser.add_argument("query")
    search_parser.add_argument("--topic")
    search_parser.add_argument("--limit", type=int, default=10)
    search_parser.add_argument("--json", action="store_true")

    latest = sub.add_parser("latest", help="Show latest conversation for a topic")
    latest.add_argument("--topic", required=True)
    latest.add_argument("--full", action="store_true")

    sub.add_parser("list", help="List archived conversations")
    sub.add_parser("stats", help="Show database statistics")

    serve_parser = sub.add_parser("serve", help="Start local web UI")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8765)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.command == "init":
        path = init_db()
        print(f"Initialized {path}")
        print(f"Raw folder: {RAW_DIR}")
        print(f"Summary folder: {SUMMARY_DIR}")
    elif args.command == "archive":
        result = archive_conversation(
            topic=args.topic,
            title=args.title,
            summary=read_text_file(args.summary_file) or "",
            raw_text=read_text_file(args.raw_file),
            decisions=args.decision,
            tags=args.tag,
        )
        print(json.dumps(result, indent=2))
    elif args.command == "search":
        rows = search(args.query, topic=args.topic, limit=args.limit)
        if args.json:
            print(json.dumps([dict(row) for row in rows], indent=2, default=str))
        else:
            for row in rows:
                print(f"#{row['conversation_id']} [{row['topic']}] {row['title']} ({row['role']})")
                print((row["excerpt"] or row["content"]).replace("\n", " ")[:500])
                print()
            if not rows:
                print("No matches.")
    elif args.command == "latest":
        record = latest_for_topic(args.topic)
        if record is None:
            print(f"No archived conversation found for topic: {args.topic}")
            return 1
        print_conversation(record, full=args.full)
    elif args.command == "list":
        for row in list_conversations():
            print(f"#{row['id']} [{row['topic']}] {row['title']} — {row['created_at']}")
    elif args.command == "stats":
        print(json.dumps(stats(), indent=2))
    elif args.command == "serve":
        serve(args.host, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
