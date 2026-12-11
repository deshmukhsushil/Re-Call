import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import ai_memory


class AiMemoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.db = self.base / "test.db"
        ai_memory.BASE_DIR = self.base
        ai_memory.RAW_DIR = self.base / "raw"
        ai_memory.SUMMARY_DIR = self.base / "summaries"
        ai_memory.init_db(self.db)

    def tearDown(self):
        self.temp.cleanup()

    def test_archive_search_and_latest(self):
        result = ai_memory.archive_conversation(
            topic="consulting-project",
            title="Consulting project discussion",
            summary="The project should combine consulting impact with a compact Polars and dbt technical stack.",
            raw_text="Raw note: contracts took three days and now take under two hours.",
            decisions=["Do not attach the resume in the first outreach email."],
            tags=["consulting", "resume"],
            db_path=self.db,
        )

        self.assertGreater(result["id"], 0)
        self.assertTrue((self.base / result["summary_path"]).exists())
        self.assertTrue((self.base / result["raw_path"]).exists())

        hits = ai_memory.search("Polars dbt", db_path=self.db)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["topic"], "consulting-project")

        latest = ai_memory.latest_for_topic("consulting-project", db_path=self.db)
        self.assertIsNotNone(latest)
        self.assertEqual(latest["conversation"]["id"], result["id"])
        self.assertIn("Do not attach", latest["decisions"][0])

    def test_normalize_capture_payload_derives_title_and_topic(self):
        payload = ai_memory.normalize_capture_payload(
            {
                "raw": "First useful line\nSecond line",
                "instructions": "Archive under resume skills",
                "source_url": "https://chat.example.com/c/123",
                "tags": ["Capture", "Resume"],
            }
        )
        self.assertEqual(payload["title"], "First useful line")
        self.assertEqual(payload["topic"], "first-useful-line")
        self.assertIn("Capture instruction:", payload["summary"])
        self.assertIn("chat-example-com", payload["tags"])

    def test_api_token_is_persisted_locally(self):
        token = ai_memory.api_token()
        self.assertTrue(token)
        self.assertEqual(token, ai_memory.api_token())
        self.assertTrue((self.base / ".api-token").exists())

    def test_derived_session_and_csrf_tokens_are_stable_and_distinct(self):
        self.assertEqual(ai_memory.session_token(), ai_memory.session_token())
        self.assertEqual(ai_memory.csrf_token(), ai_memory.csrf_token())
        self.assertNotEqual(ai_memory.session_token(), ai_memory.csrf_token())
        self.assertNotEqual(ai_memory.session_token(), ai_memory.api_token())

    def test_capture_lists_are_capped(self):
        payload = ai_memory.normalize_capture_payload(
            {
                "raw": "capture",
                "decisions": ["decision"] * 150,
                "tags": ["tag"] * 100,
            }
        )
        self.assertEqual(len(payload["decisions"]), 100)
        self.assertLessEqual(len(payload["tags"]), 50)

    def test_canonicalize_transcript_roles_blocks_and_hash(self):
        transcript = ai_memory.canonicalize_transcript(
            {
                "messages": [
                    {"role": "human", "content": "Question", "timestamp": "ignored"},
                    {
                        "role": "model",
                        "content": [
                            {"type": "text", "text": "Answer"},
                            {"type": "code", "language": "python", "code": "print('ok')"},
                        ],
                    },
                ]
            }
        )
        self.assertIsNotNone(transcript)
        self.assertEqual([m["role"] for m in transcript["messages"]], ["user", "assistant"])
        self.assertIn("```python", transcript["messages"][1]["content"])
        first_hash = ai_memory.transcript_hash(transcript)

        same_transcript = ai_memory.canonicalize_transcript(
            [
                {"author": "user", "text": "Question", "metadata": "different"},
                {"sender": "assistant", "body": transcript["messages"][1]["content"]},
            ]
        )
        self.assertEqual(first_hash, ai_memory.transcript_hash(same_transcript))

    def test_archive_transcript_dedupes_and_is_searchable(self):
        transcript = {
            "messages": [
                {"role": "user", "content": "Unique Polars question"},
                {"role": "assistant", "content": "Use Polars with lazy execution."},
            ]
        }
        first = ai_memory.archive_conversation(
            topic="transcript-test",
            title="Transcript test",
            summary="",
            transcript=transcript,
            db_path=self.db,
        )
        second = ai_memory.archive_conversation(
            topic="transcript-test",
            title="Transcript test duplicate",
            summary="",
            transcript=transcript,
            db_path=self.db,
        )
        self.assertEqual(first["id"], second["id"])
        self.assertTrue(second["duplicate"])
        self.assertTrue(first["transcript_hash"])

        record = ai_memory.get_conversation(first["id"], db_path=self.db)
        self.assertEqual(record["transcript"]["messages"][0]["role"], "user")
        self.assertEqual(record["transcript"]["messages"][1]["content"], "Use Polars with lazy execution.")
        hits = ai_memory.search("Polars lazy", db_path=self.db)
        self.assertTrue(hits)

    def test_canonicalize_transcript_preserves_tools(self):
        transcript = ai_memory.canonicalize_transcript(
            {
                "messages": [
                    {
                        "role": "assistant",
                        "content": "I searched and found it.",
                        "tools": [
                            "web_search",
                            {"name": "python", "detail": "ran code"},
                            {"name": "python", "detail": "ran code"},
                        ],
                    }
                ]
            }
        )
        self.assertIsNotNone(transcript)
        self.assertEqual(transcript["schema_version"], 2)
        self.assertEqual(
            transcript["messages"][0]["tools"],
            [{"name": "web_search"}, {"name": "python", "detail": "ran code"}],
        )
        rendered = ai_memory.render_transcript_text(transcript)
        self.assertIn("[Tools: web_search; python — ran code]", rendered)

    def test_search_handles_punctuation(self):
        ai_memory.archive_conversation(
            topic="topic",
            title="Title",
            summary="A simple summary.",
            db_path=self.db,
        )
        self.assertEqual(ai_memory.search("!!! ???", db_path=self.db), [])

    def test_init_is_idempotent(self):
        ai_memory.init_db(self.db)
        ai_memory.init_db(self.db)
        with sqlite3.connect(self.db) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
                )
            }
        self.assertIn("conversations", tables)
        self.assertIn("search_fts", tables)


if __name__ == "__main__":
    unittest.main()
