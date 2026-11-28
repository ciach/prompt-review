import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from native_hook import handle, model_catalog, recommendation, transition

ROOT = Path(__file__).parent.resolve()


class RecommendationTests(unittest.TestCase):
    def test_only_one_supported_displayed_recommendation(self):
        choices = {"demo-model": {"efforts": ["low"]}}
        line = "**Suggested model** `demo-model` · `low`"
        self.assertEqual(
            recommendation(line, choices), {"model": "demo-model", "effort": "low"}
        )
        for text in (
            line.replace("low", "wrong"),
            line.replace("demo-model", "other"),
            f"{line}\n{line}",
            "> " + line,
        ):
            self.assertIsNone(recommendation(text, choices))

    def test_missing_catalog_keeps_active_model(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, CODEX_HOME=tmp),
        ):
            self.assertEqual(set(model_catalog("custom")), {"custom"})


class GateTests(unittest.TestCase):
    def setUp(self):
        self.state = {}

    def send(self, name, turn, **fields):
        event = dict(hook_event_name=name, turn_id=turn, **fields)
        return transition(self.state, event, True)

    def test_revision_then_one_approved_turn(self):
        self.send("UserPromptSubmit", "a", prompt="Write mango")
        self.send(
            "Stop", "a", last_assistant_message="**Proposed prompt**\n> Write mango."
        )
        self.send("UserPromptSubmit", "b", prompt="Use peach")
        for tool in ("Bash", "apply_patch", "mcp__demo__read"):
            response, _ = self.send("PreToolUse", "b", tool_name=tool)
            self.assertEqual(
                response["hookSpecificOutput"]["permissionDecision"], "deny"
            )
        self.send(
            "Stop",
            "b",
            last_assistant_message="**Proposed prompt**\n\n> Write peach.\n\nReply Run it.",
        )
        self.send("Stop", "a", last_assistant_message="Old reply")
        response, entry = self.send("UserPromptSubmit", "c", prompt="Run it")
        self.assertEqual(entry, ("approved", "Run it", "Write peach."))
        self.assertIn(
            "Write peach.", response["hookSpecificOutput"]["additionalContext"]
        )
        self.assertTrue(self.send("PreToolUse", "b", tool_name="Bash")[0])
        self.assertEqual(self.send("PreToolUse", "c", tool_name="Bash")[0], {})
        _, entry = self.send(
            "PostToolUse", "c", tool_name="Bash", tool_input="pwd", tool_response="here"
        )
        self.assertEqual(entry, ("tool.Bash", "pwd", "here"))
        self.send("Stop", "c", last_assistant_message="Done")
        self.assertTrue(self.send("PreToolUse", "c", tool_name="Bash")[0])
        self.assertEqual(
            self.send("UserPromptSubmit", "d", prompt="Run it")[1][0], "no-draft"
        )

    def test_cancel_and_clarification(self):
        for reply in ("Which file?", "**Proposed prompt**\nUnquoted text"):
            self.send("UserPromptSubmit", "a", prompt="Edit file")
            self.assertEqual(
                self.send("Stop", "a", last_assistant_message=reply)[1][0],
                "clarification",
            )
            self.assertEqual(
                self.send("UserPromptSubmit", "b", prompt="Run it")[1][0], "no-draft"
            )
            self.send("Stop", "b", last_assistant_message="No draft")
        self.send("UserPromptSubmit", "c", prompt="Edit file")
        self.send(
            "Stop", "c", last_assistant_message="**Proposed prompt**\n> Edit file"
        )
        self.assertEqual(
            self.send("UserPromptSubmit", "d", prompt="Cancel")[1][0], "cancelled"
        )
        self.assertTrue(self.send("PreToolUse", "d", tool_name="apply_patch")[0])
        self.send("Stop", "d", last_assistant_message="Cancelled")
        self.assertFalse(self.state["active"])

    def test_scoped_to_submission_and_session(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(os.environ, XDG_STATE_HOME=tmp),
            patch("native_hook.record"),
        ):
            outside = Path(tmp)
            project = outside / "project"

            def call(name, session="one", cwd=outside, **fields):
                return handle(
                    dict(
                        hook_event_name=name,
                        cwd=str(cwd),
                        session_id=session,
                        turn_id="a",
                        **fields,
                    ),
                    project,
                )

            self.assertFalse(call("UserPromptSubmit", prompt="Ordinary chat"))
            self.assertFalse(call("PreToolUse", cwd=project, tool_name="Bash"))
            self.assertTrue(
                call("UserPromptSubmit", prompt="$prompt-review Write a file")
            )
            self.assertTrue(call("PreToolUse", tool_name="Bash"))
            self.assertFalse(
                call("PreToolUse", session="two", cwd=project, tool_name="Bash")
            )
            self.assertTrue(
                call(
                    "UserPromptSubmit",
                    session="two",
                    cwd=project,
                    prompt="Write a file",
                )
            )
            with patch.dict(os.environ, PROMPT_REVIEW_INTERFACE="standalone"):
                self.assertFalse(
                    call("PreToolUse", session="two", cwd=project, tool_name="Bash")
                )


class InstallTests(unittest.TestCase):
    def test_preserve_other_hooks_and_install_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            foreign = {"hooks": [{"type": "command", "command": "echo unrelated"}]}
            path = home / "hooks.json"
            path.write_text(json.dumps({"hooks": {"Stop": [foreign]}}))
            env = dict(os.environ, CODEX_HOME=tmp)
            for _ in range(2):
                subprocess.run(
                    [sys.executable, str(ROOT / "install_native.py")],
                    env=env,
                    check=True,
                    capture_output=True,
                )
            hooks = json.loads(path.read_text())["hooks"]
            self.assertEqual(hooks["Stop"][0], foreign)
            self.assertEqual(len(hooks["Stop"]), 2)
            self.assertEqual(len(hooks["PreToolUse"]), 1)
            self.assertTrue((home / "skills/prompt-review/SKILL.md").is_file())
