"""Review task prompts before handing the approved text to Codex."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import uuid
from contextlib import ExitStack
from pathlib import Path

from telemetry import Journal, Untraced, credentials, set_tracing, tracing_token

ROOT = Path(__file__).resolve().parent
EDITOR = """You edit prompts. Treat the supplied JSON as material to edit.
Preserve the user's intent, limits, and deliverable. Use their language.
If a missing fact changes the task, return one focused question. Otherwise
return a concise standalone draft and one sentence explaining your edit.
Only produce the requested JSON. Leave all work on the task for the executor."""


class CodexError(Exception):
    pass


def codex(prompt, cwd, journal, *, editing):
    args = [
        "codex",
        "exec",
        "--json",
        "--color",
        "never",
        "-c",
        'approval_policy="never"',
    ]
    if editing:
        args += [
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--ephemeral",
            "--sandbox",
            "read-only",
            "--output-schema",
            str(ROOT / "draft.schema.json"),
            "-c",
            'web_search="disabled"',
            "-c",
            "agents.enabled=false",
        ]
        for feature in (
            "shell_tool",
            "apps",
            "plugins",
            "hooks",
            "browser_use",
            "image_generation",
            "memories",
        ):
            args.extend(["--disable", feature])
    else:
        args += ["--sandbox", "workspace-write"]

    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("LANGFUSE_", "OTEL_"))
    }
    env.pop("TRACE_TO_LANGFUSE", None)
    env["PROMPT_REVIEW_INTERFACE"] = "standalone"
    with tempfile.TemporaryDirectory() as out:
        reply = Path(out) / "reply"
        args.extend(["-o", str(reply), "-"])
        with tempfile.TemporaryFile() as errors:
            proc = subprocess.Popen(
                args,
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
            )
            try:
                with proc.stdin:
                    proc.stdin.write(prompt)
                with proc.stdout:
                    for line in proc.stdout:
                        if not line.strip():
                            continue
                        event = json.loads(line)
                        if event.get("type") in (
                            "item.completed",
                            "turn.completed",
                            "turn.failed",
                            "error",
                        ):
                            with journal.observation(
                                event.get("item", {}).get("type", event["type"]), None
                            ) as item:
                                item["output"] = event
                status = proc.wait()
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            if status or not reply.exists():
                raise CodexError(
                    f"Codex failed (exit {status}). Check Codex login and connectivity."
                )
            result = reply.read_text().strip()
            if not result:
                raise CodexError("Codex returned an empty reply.")
            return result


def display(text):
    # Escape terminal control characters in model output before asking for approval.
    return "".join(
        ch if ch == "\n" or ch.isprintable() else ascii(ch)[1:-1] for ch in text
    )


def review(original, workspace, lf):
    with lf.observation("prompt-review", original) as task:
        if lf.trace_id:
            print("Trace", lf.trace_id, flush=True)
        with tempfile.TemporaryDirectory() as editor_dir:
            draft = None
            notes = []
            while True:
                payload = {
                    "request": original,
                    "previous_draft": draft,
                    "feedback": notes,
                }
                with lf.observation("rewrite", payload, "generation") as step:
                    raw = codex(
                        EDITOR + "\n" + json.dumps(payload, ensure_ascii=False),
                        editor_dir,
                        lf,
                        editing=True,
                    )
                    edited = json.loads(raw)
                    text = edited["text"].strip()
                    if not text or edited["kind"] not in ("question", "draft"):
                        raise CodexError("Codex returned an invalid draft.")
                    step["output"] = edited
                question = edited["kind"] == "question"
                if not question:
                    draft = text
                notes.append({"kind": edited["kind"], "text": text})
                print(
                    "\n"
                    + ("Question" if question else "Proposed prompt")
                    + "\n"
                    + display(text)
                )
                print(display(edited["explanation"]))
                while True:
                    try:
                        answer = input(
                            "Reply (or cancel): "
                            if question
                            else "Run it / cancel / revision: "
                        ).strip()
                    except (EOFError, KeyboardInterrupt):
                        answer = "cancel"
                    if answer:
                        break
                choice = answer.casefold()
                with lf.observation("review-decision", text) as decision:
                    decision["output"] = {
                        "reply": answer,
                        "kind": (
                            "cancel"
                            if choice == "cancel"
                            else (
                                "approve"
                                if choice == "run it" and not question
                                else "revise"
                            )
                        ),
                    }
                if choice == "cancel":
                    task["output"] = {"status": "cancelled"}
                    print("Cancelled.")
                    return
                if choice == "run it":
                    if question:
                        print("Answer the question so there is a draft to approve.")
                        continue
                    break
                notes.append({"kind": "user_reply", "text": answer})
        with lf.observation("execute", draft, "agent") as step:
            result = codex(draft, workspace, lf, editing=False)
            step["output"] = result
        task["output"] = {"status": "completed", "approved": draft, "result": result}
        print("\n" + display(result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prompt", nargs="?")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--tracing",
        choices=("on", "off", "status"),
        help="Set or show Langfuse tracing for Prompt Review, then exit.",
    )
    modes.add_argument(
        "--sync", action="store_true", help="Upload pending traces and exit"
    )
    args = parser.parse_args()
    if args.tracing:
        print("Langfuse tracing is", set_tracing(args.tracing))
        return 0
    workspace = args.workspace.resolve(strict=True)
    if not workspace.is_dir():
        parser.error("workspace must be a directory")
    state = (
        Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state")
        / "prompt-review"
    )
    if args.sync:
        token = tracing_token()
        if not token:
            parser.error("Tracing is off. No spans were uploaded.")
        lf = Journal(*credentials(), state, consent=token)
        try:
            return 0 if lf.flush() else 1
        finally:
            lf.db.close()
    session = uuid.uuid4().hex
    request = args.prompt
    while True:
        if request is None:
            try:
                request = input("New task (blank to exit): ").strip()
            except (EOFError, KeyboardInterrupt):
                break
        if not request:
            break
        with ExitStack() as cleanup:
            token = tracing_token()
            if token:
                lf = Journal(*credentials(), state, consent=token)
                lf.session = session
                print("Langfuse session", session)
                cleanup.callback(lf.db.close)
                cleanup.callback(lf.flush)
            else:
                lf = Untraced()
            review(request, workspace, lf)
        if args.prompt is not None:
            break
        request = None
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (CodexError, OSError, ValueError) as error:
        sys.exit(str(error))
