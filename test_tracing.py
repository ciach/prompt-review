import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import native_hook
import review
from telemetry import Journal, Untraced, set_tracing, tracing_token


class ConsentTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.enterContext(
            patch.dict(
                os.environ,
                HOME=tmp,
                XDG_STATE_HOME=tmp,
                LANGFUSE_BASE_URL="http://localhost:1",
                LANGFUSE_PUBLIC_KEY="test",
                LANGFUSE_SECRET_KEY="test",
                PROMPT_REVIEW_INTERFACE="",
            )
        )
        self.dir = self.root / "prompt-review"

    def submit(self, session, prompt, model="test-model"):
        event = dict(
            session_id=session,
            turn_id=session,
            cwd=str(self.root),
            hook_event_name="UserPromptSubmit",
            prompt=prompt,
            model=model,
        )
        return native_hook.handle(event, self.root)

    def test_credentials_alone_do_not_create_or_backfill_traces(self):
        config = self.root / ".config/prompt-review/langfuse.json"
        config.parent.mkdir(parents=True)
        config.write_text(
            json.dumps(
                {k: v for k, v in os.environ.items() if k.startswith("LANGFUSE_")}
            )
        )
        self.submit("private", "private task")
        self.assertEqual(list(self.dir.glob("*.sqlite3")), [])
        set_tracing("on")
        self.submit("private", "still private")
        self.assertEqual(list(self.dir.glob("*.sqlite3")), [])
        response = self.submit("shared", "trace this")
        (database,) = self.dir.glob("*.sqlite3")
        db = sqlite3.connect(database)
        self.addCleanup(db.close)
        span = json.loads(db.execute("select payload from pending").fetchone()[0])
        attrs = {a["key"]: a["value"]["stringValue"] for a in span["attributes"]}
        recorded = json.loads(attrs["langfuse.observation.input"])
        self.assertEqual(recorded["review_model"], "test-model")
        self.assertEqual(
            recorded["hook_context"],
            response["hookSpecificOutput"]["additionalContext"],
        )
        self.assertEqual(recorded["user_input"], "trace this")
        self.assertEqual(len(recorded["review_instructions_sha256"]), 64)
        set_tracing("off")
        self.submit("shared", "private revision")
        set_tracing("on")
        self.submit("shared", "still private revision")
        self.assertEqual(db.execute("select count(*) from pending").fetchone()[0], 1)

    def test_disable_prevents_pending_upload_and_open_span_commit(self):
        set_tracing("on")
        token = tracing_token()
        journal = Journal("http://localhost:1", "p", "s", self.dir, consent=token)
        self.addCleanup(journal.db.close)
        with journal.observation("permitted", "sample"):
            pass
        with journal.observation("in progress", "sample"):
            set_tracing("off")
        with patch("telemetry.build_opener") as net:
            self.assertFalse(journal.flush())
            net.assert_not_called()
        self.assertEqual(
            journal.db.execute("select count(*) from pending").fetchone()[0], 1
        )
        self.assertEqual(set_tracing("on"), "on")
        self.assertNotEqual(tracing_token(), token)

    def test_standalone_runs_off_and_sync_cannot_upload(self):
        with (
            patch.object(sys, "argv", ["review.py", "test"]),
            patch.object(review, "review") as run,
            redirect_stdout(io.StringIO()),
        ):
            review.main()
        self.assertIsInstance(run.call_args.args[-1], Untraced)
        self.assertFalse(self.dir.exists())
        with (
            patch.object(sys, "argv", ["review.py", "--sync"]),
            patch.object(review, "Journal") as journal,
            patch("sys.stderr", io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            review.main()
        journal.assert_not_called()
