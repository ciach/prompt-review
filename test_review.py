import base64
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import review
from telemetry import Journal


class WorkflowTest(unittest.TestCase):
    def test_only_latest_draft_runs_and_cancel_never_dispatches(self):
        drafts = [
            {"kind": "draft", "text": t, "explanation": "Clearer wording."}
            for t in ("Write mango.", "Write peach.", "Write mango.")
        ]
        calls = []

        def fake_codex(prompt, cwd, journal, *, editing):
            calls.append((editing, prompt))
            return json.dumps(drafts.pop(0)) if editing else "peach"

        received = []

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                self.server.test.assertEqual(self.path, "/api/public/otel/v1/traces")
                self.server.test.assertEqual(
                    self.headers["Authorization"],
                    "Basic " + base64.b64encode(b"pk:sk").decode(),
                )
                received.extend(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))[
                        "resourceSpans"
                    ][0]["scopeSpans"][0]["spans"]
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        with (
            tempfile.TemporaryDirectory() as directory,
            HTTPServer(("127.0.0.1", 0), Receiver) as server,
        ):
            server.test = self
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            journal = Journal(
                f"http://127.0.0.1:{server.server_port}", "pk", "sk", Path(directory)
            )
            try:
                with (
                    patch.object(review, "codex", fake_codex),
                    patch(
                        "builtins.input", side_effect=["use peach", "Run it", "cancel"]
                    ),
                    redirect_stdout(io.StringIO()),
                ):
                    review.review("write mango", directory, journal)
                    review.review("write mango", directory, journal)
                self.assertEqual([p for edit, p in calls if not edit], ["Write peach."])
                self.assertTrue(journal.flush())
                self.assertEqual(len({s["traceId"] for s in received}), 2)
                self.assertEqual([s["name"] for s in received].count("execute"), 1)
                decisions = [
                    json.loads(
                        next(
                            a["value"]["stringValue"]
                            for a in s["attributes"]
                            if a["key"] == "langfuse.observation.output"
                        )
                    )["kind"]
                    for s in received
                    if s["name"] == "review-decision"
                ]
                self.assertEqual(decisions, ["revise", "approve", "cancel"])
                self.assertEqual(
                    journal.db.execute("SELECT count(*) FROM pending").fetchone()[0], 0
                )
            finally:
                journal.db.close()
                server.shutdown()
                worker.join()

    def test_outage_retains_payload_for_retry_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            # The endpoint never starts listening.
            base = "http://127.0.0.1:1"
            first = Journal(base, "pk", "sk", Path(directory))
            with first.observation("review", "original") as span:
                span["output"] = "draft"
            self.assertFalse(first.flush())
            first.db.close()
            second = Journal(base, "pk", "sk", Path(directory))
            saved = json.loads(
                second.db.execute("SELECT payload FROM pending").fetchone()[0]
            )
            self.assertEqual(saved["name"], "review")
            second.db.close()


if __name__ == "__main__":
    unittest.main()
