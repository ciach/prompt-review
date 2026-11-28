"""Native Codex hook. Only the installed project and explicit skill sessions opt in."""

import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from telemetry import Journal

MENTION = re.compile(r"^(?:\$prompt-review(?=\s|$)|\[\$prompt-review\]\([^)]+\))")
HEADER = "**Proposed prompt**"
GUIDE = (
    (Path(__file__).parent / "skills/prompt-review/SKILL.md")
    .read_text()
    .split("---", 2)[2]
    .strip()
)


def instructions(text):
    return {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": text,
        }
    }


def deny():
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "Prompt review is awaiting approval of the latest draft.",
        }
    }


def draft_text(message):
    lines = (message or "").strip().splitlines()
    if not lines or lines.pop(0).strip() != HEADER:
        return ""
    while lines and not lines[0].strip():
        lines.pop(0)
    quoted = []
    for line in lines:
        if not line.startswith(">"):
            break
        quoted.append(line[1:].removeprefix(" "))
    return "\n".join(quoted).strip()


MODEL_LINE = re.compile(
    r"^\*\*Suggested model\*\*\s+`([a-zA-Z0-9._-]+)` · `([a-zA-Z0-9_-]+)`[ \t]*$",
    re.MULTILINE,
)


def model_catalog(current):
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    try:
        models = json.loads((home / "models_cache.json").read_text())["models"]
        catalog = {
            m["slug"]: {
                "description": m.get("description", ""),
                "efforts": [
                    level["effort"] for level in m.get("supported_reasoning_levels", [])
                ],
            }
            for m in models
            if m.get("visibility") == "list"
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        catalog = {}
    if current and current not in catalog:
        catalog[current] = {"description": "Current session model", "efforts": []}
    return catalog


def recommendation(message, candidates):
    matches = MODEL_LINE.findall(message or "")
    if len(matches) == 1:
        model, effort = matches[0]
        if model in candidates and (
            effort == "current" or effort in candidates[model]["efforts"]
        ):
            return {"model": model, "effort": effort}
    return None


@contextmanager
def locked_state(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = path.read_text() if path.exists() else "{}"
        state = json.loads(old)
        yield state
        new = json.dumps(state, ensure_ascii=False)
        if new != old:
            tmp = path.with_suffix(".tmp")
            tmp.write_text(new)
            tmp.replace(path)


def transition(state, event, default):
    name = event["hook_event_name"]
    turn = event.get("turn_id")
    if not turn:
        if name == "PreToolUse" and state.get("active"):
            return deny(), None
        return {}, None
    if name == "UserPromptSubmit":
        prompt = event["prompt"].strip()
        command = prompt.casefold()
        active = state.get("active", False)
        if not (default or active or MENTION.match(prompt)):
            return {}, None
        if event.get("agent_id"):
            return {}, None
        previous = state.get("draft")
        phase = state.get("phase")
        ready = active and phase == "pending" and previous
        cancel = command in ("cancel", "cancel it")
        run = command in ("run it", "run suggested")
        if ready and run:
            if command == "run suggested":
                suggested = state.get("suggested")
                if not suggested or event.get("model") != suggested["model"]:
                    state["turn"] = turn
                    if suggested:
                        switch = "/model " + suggested["model"]
                        if suggested["effort"] != "current":
                            switch += " --reasoning=" + suggested["effort"]
                        reply = (
                            f"Tell the user to enter `{switch}` in the Codex composer, then reply "
                            "Run suggested again. The switch changes this chat's model."
                        )
                    else:
                        reply = (
                            "Explain that this draft has no verified model recommendation. "
                            "Offer Rephrase for a fresh suggestion or Run it with the current model."
                        )
                    return instructions(
                        reply + " Keep the draft pending. Use no tools."
                    ), ("suggestion-pending", prompt, suggested)

            state.update(phase="execute", turn=turn, draft=None, choice=command)
            return instructions(
                "Execute only the approved draft below. Normal permissions still apply.\n\n"
                + previous
            ), ("approved", prompt, previous)
        if run or cancel or (command == "rephrase" and not ready):
            if not active:
                state.clear()
            state.update(active=True, phase="closed", turn=turn, draft=None)
            reply = (
                "Confirm cancellation."
                if cancel
                else "Tell the user there is no pending draft for this action."
            )
            return instructions(reply + " Use no tools."), (
                "cancelled" if cancel else "no-draft",
                prompt,
                None,
            )
        revision = active and phase in ("pending", "draft")
        if not revision:
            state.update(
                trace=secrets.token_hex(16),
                root=secrets.token_hex(8),
                started=time.time_ns(),
                original=prompt,
            )
        current = event.get("model")
        candidates = model_catalog(current)
        state.update(
            active=True,
            phase="draft",
            turn=turn,
            draft=None,
            suggested=None,
            candidates=candidates,
        )
        context = f"Active model: {current or 'unknown'}. Candidate models and efforts: {json.dumps(candidates)}"
        if command == "rephrase" and previous:
            context += (
                "\nReword this latest draft while preserving its task and constraints:\n"
                + previous
            )
        return instructions(GUIDE + "\n\n" + context), (
            "revision" if revision else "request",
            prompt,
            None,
        )
    if name == "PreToolUse":
        same_turn = state.get("turn") == turn
        if (state.get("active") or same_turn) and not (
            same_turn and state.get("phase") == "execute"
        ):
            return deny(), ("tool-blocked", event.get("tool_name"), None)
        return {}, None
    if not state.get("active") or state.get("turn") != turn or event.get("agent_id"):
        return {}, None
    if name == "PostToolUse" and state["phase"] == "execute":
        return {}, (
            "tool." + event["tool_name"],
            event.get("tool_input"),
            event.get("tool_response"),
        )
    if name == "Stop":
        message = event.get("last_assistant_message") or ""
        phase = state["phase"]
        if phase == "draft":
            draft = draft_text(message)
            candidates = state.pop("candidates", {})
            state.update(
                phase="pending",
                draft=draft,
                suggested=recommendation(message, candidates) if draft else None,
            )
            return {}, ("draft" if state["draft"] else "clarification", None, message)
        if phase in ("execute", "closed"):
            state.update(active=False, phase="idle", draft=None)
            return {}, ("result" if phase == "execute" else "closed", None, message)
    return {}, None


def record(state, event, entry, folder):
    keys = ("LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")
    if not entry or not state.get("trace"):
        return
    config = Path.home() / ".config/prompt-review/langfuse.json"
    settings = json.loads(config.read_text()) if config.exists() else os.environ
    if not all(settings.get(key) for key in keys):
        raise ValueError("Langfuse environment missing")
    journal = Journal(*(settings[k] for k in keys), folder)
    try:
        journal.session = event["session_id"]
        journal.trace_id, journal.parent = state["trace"], state["root"]
        name, inp, output = entry
        if name in {
            "draft",
            "suggestion-pending",
            "approved",
            "result",
            "cancelled",
            "revision",
        }:
            inp = {
                "input": inp,
                "suggested": state.get("suggested"),
                "choice": state.get("choice")
                if name == "result"
                else (
                    event.get("prompt", "").strip()
                    if name
                    in {"approved", "suggestion-pending", "cancelled", "revision"}
                    else None
                ),
                "observed_model": event.get("model"),
            }
        with journal.observation(name, inp) as span:
            span["output"] = output
        if name in ("result", "closed"):
            journal.parent = None
            with journal.observation(
                "native-prompt-review",
                state["original"],
                trace_id=state["trace"],
                span_id=state["root"],
                started=state["started"],
            ) as span:
                span["output"] = output
        if event["hook_event_name"] == "Stop":
            journal.flush()
    finally:
        journal.db.close()


def handle(event, project):
    if os.getenv("PROMPT_REVIEW_INTERFACE") == "standalone":
        return {}
    os.umask(0o077)
    folder = (
        Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state")
        / "prompt-review"
    )
    session = hashlib.sha256(event["session_id"].encode()).hexdigest()
    path = folder / "native" / (session + ".json")
    default = Path(event["cwd"]).resolve().is_relative_to(project)
    explicit = MENTION.match(event.get("prompt", "").lstrip())
    submitted = event["hook_event_name"] == "UserPromptSubmit"
    if not (submitted and (default or explicit) or path.exists()):
        return {}
    with locked_state(path) as state:
        response, entry = transition(state, event, default)
        snapshot = state.copy()
    try:
        record(snapshot, event, entry, folder)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        print("Prompt review tracing failed: " + type(error).__name__, file=sys.stderr)
    return response


if __name__ == "__main__":
    event = json.load(sys.stdin)
    try:
        response = handle(event, Path(sys.argv[1]).resolve())
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        print("Prompt review hook error: " + type(error).__name__, file=sys.stderr)
        if event["hook_event_name"] == "PreToolUse":
            response = deny()
        elif event["hook_event_name"] == "UserPromptSubmit":
            response = {
                "decision": "block",
                "reason": "Prompt review state unavailable.",
            }
        else:
            response = {}
    print(json.dumps(response))
