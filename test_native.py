import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from native_hook import (
    belongs_to_worker,
    early_worker_result,
    handle,
    model_catalog,
    recommendation,
    transition,
)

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

    def prepare_suggestion(self):
        candidates = {"demo-model": {"efforts": ["low"]}}
        with patch("native_hook.model_catalog", return_value=candidates):
            self.send("UserPromptSubmit", "a", prompt="Write mango")
        self.send(
            "Stop",
            "a",
            last_assistant_message="**Proposed prompt**\n> Write mango.\n\n**Suggested model** `demo-model` · `low`",
        )

    def test_numbered_choices_apply_to_the_displayed_draft(self):
        for key, phase, action in (
            ("1", "execute", "approved"),
            ("2", "delegate", "approved"),
            ("3", "draft", "revision"),
            ("4", "closed", "cancelled"),
        ):
            with self.subTest(key=key):
                self.state.clear()
                self.prepare_suggestion()
                response, entry = self.send(
                    "UserPromptSubmit", "choice", prompt=key, model="another"
                )
                self.assertEqual((self.state["phase"], entry[0]), (phase, action))
                if key in ("1", "2", "3"):
                    self.assertIn(
                        "Write mango.",
                        response["hookSpecificOutput"]["additionalContext"],
                    )
                if key == "2":
                    self.assertEqual(self.state["choice"], "run suggested")

    def test_numbers_in_new_requests_clarifications_and_edits_remain_text(self):
        self.assertEqual(
            self.send("UserPromptSubmit", "a", prompt="1")[1], ("request", "1", None)
        )
        self.send("Stop", "a", last_assistant_message="How many files?")
        self.assertEqual(
            self.send("UserPromptSubmit", "b", prompt="4")[1], ("revision", "4", None)
        )
        self.send(
            "Stop", "b", last_assistant_message="**Proposed prompt**\n> Use four files."
        )
        self.assertEqual(
            self.send("UserPromptSubmit", "c", prompt="2 files instead")[1],
            ("revision", "2 files instead", None),
        )

    def approve_worker(self):
        self.prepare_suggestion()
        reply, entry = self.send(
            "UserPromptSubmit", "approve", prompt="Run suggested", model="another"
        )
        self.assertEqual(entry, ("approved", "Run suggested", "Write mango."))
        return json.loads(
            reply["hookSpecificOutput"]["additionalContext"].splitlines()[-1]
        )

    def test_native_worker_owns_execution_and_returns_result(self):
        args = self.approve_worker()
        self.assertEqual(args["message"], "Write mango.")
        self.assertEqual(args["model"], "demo-model")
        self.assertEqual(args["reasoning_effort"], "low")

        def start(params):
            return self.send(
                "PreToolUse",
                "approve",
                tool_name="collaborationspawn_agent",
                tool_input=params,
                tool_use_id="call",
            )

        for key, value in (
            ("model", "another"),
            ("reasoning_effort", "high"),
            ("fork_turns", "all"),
            ("task_name", "other"),
        ):
            self.assertTrue(start(dict(args, **{key: value}))[0])
        self.assertEqual(start(args)[0], {})
        self.assertTrue(start(args)[0])
        self.assertTrue(self.send("PreToolUse", "approve", tool_name="Bash")[0])
        worker = {"agent_id": "worker", "model": "demo-model"}
        with patch("native_hook.belongs_to_worker", return_value=False):
            self.assertEqual(
                self.send("SubagentStart", "unrelated", **worker), ({}, None)
            )
        with patch("native_hook.belongs_to_worker", return_value=True):
            response, entry = self.send("SubagentStart", "child", **worker)
        self.assertIn(
            "Write mango.", response["hookSpecificOutput"]["additionalContext"]
        )
        self.assertEqual(entry[0], "worker-start")
        self.assertTrue(
            self.send(
                "PreToolUse",
                "child",
                agent_id="other",
                model="demo-model",
                tool_name="Bash",
            )[0]
        )
        self.assertEqual(
            self.send("PreToolUse", "child", **worker, tool_name="Bash")[0], {}
        )
        self.assertEqual(
            self.send(
                "PostToolUse",
                "child",
                **worker,
                tool_name="Bash",
                tool_input="echo mango",
                tool_response="mango",
            )[1],
            ("tool.Bash", "echo mango", "mango"),
        )
        self.assertEqual(
            self.send(
                "SubagentStop", "child", **worker, last_assistant_message="mango"
            )[1][0],
            "worker-result",
        )
        self.assertEqual(
            self.send("Stop", "approve", last_assistant_message="mango")[1][0], "result"
        )
        self.assertFalse(self.state["active"])

    def test_early_reply_requires_completed_output_from_same_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state = dict(phase="delegate", spawn_call="call", worker_done=False)
            path.write_text(json.dumps(state))
            self.assertEqual(early_worker_result(path, "call", timeout=0), {})
            state.update(worker_done=True, short_result="quince")
            path.write_text(json.dumps(state))
            reply = early_worker_result(path, "call", timeout=0)
            self.assertIn("quince", reply["hookSpecificOutput"]["additionalContext"])
            self.assertEqual(early_worker_result(path, "other", timeout=0), {})
            state["short_result"] = None
            path.write_text(json.dumps(state))
            self.assertEqual(early_worker_result(path, "call", timeout=0), {})

    def test_readable_worker_names_stay_unique_after_reset(self):
        first = self.approve_worker()
        self.state.update(active=False, phase="idle")
        self.send("UserPromptSubmit", "cancel", prompt="Cancel")
        self.send("Stop", "cancel", last_assistant_message="Cancelled.")
        second = self.approve_worker()
        self.assertEqual(first["task_name"], "demo_model_1")
        self.assertEqual(second["task_name"], "demo_model_2")

    def test_worker_identity_matches_parent_and_reserved_name(self):
        agent = "12345678-1234-1234-1234-123456789abc"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"rollout-test-{agent}.jsonl"
            event = {
                "agent_id": agent,
                "session_id": "parent",
                "agent_transcript_path": str(path),
            }
            meta = {
                "id": agent,
                "parent_thread_id": "parent",
                "agent_path": "/root/expected",
            }
            path.write_text(
                json.dumps({"type": "session_meta", "payload": meta}) + "\n"
            )
            self.assertTrue(belongs_to_worker(event, "expected"))
            self.assertFalse(belongs_to_worker(event, "unrelated"))
            self.assertFalse(
                belongs_to_worker(dict(event, session_id="other"), "expected")
            )

    def test_unavailable_spawn_leaves_draft_for_another_choice(self):
        for choice in ("Cancel it", "Rephrase", "Run it"):
            self.approve_worker()
            self.assertEqual(
                self.send("Stop", "approve", last_assistant_message="Unavailable")[1][
                    0
                ],
                "dispatch-unavailable",
            )
            self.assertEqual(self.state["draft"], "Write mango.")
            _, entry = self.send("UserPromptSubmit", "next", prompt=choice)
            self.assertEqual(
                entry[0],
                {
                    "Cancel it": "cancelled",
                    "Rephrase": "revision",
                    "Run it": "approved",
                }[choice],
            )
            self.state.clear()

    def test_draft_from_previous_version_can_still_run(self):
        self.state.update(active=True, phase="pending", draft="Old draft")
        self.assertEqual(
            self.send("UserPromptSubmit", "b", prompt="Run suggested")[1][0],
            "suggestion-pending",
        )
        self.assertEqual(
            self.send("UserPromptSubmit", "c", prompt="Run it")[1][2], "Old draft"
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
