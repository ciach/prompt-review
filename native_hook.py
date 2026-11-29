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
from datetime import UTC, datetime
from pathlib import Path

from telemetry import Journal, credentials, tracing_token

MENTION = re.compile(r"^(?:\$prompt-review(?=\s|$)|\[\$prompt-review\]\([^)]+\))")
HEADER = "**Proposed prompt**"
SHORTCUTS = {"1": "run it", "2": "run suggested", "3": "rephrase", "4": "cancel it"}
RESULT_STYLE = (
    "Lead with the answer or deliverable. For shell output, show a short descriptive "
    "label and the verbatim output in a fenced text block. Respect exact-output or "
    "machine-readable formats. Report a failure plainly if one occurred."
)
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


def deny(reason="Prompt review is awaiting approval of the latest draft."):
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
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


def belongs_to_worker(event, task_name):
    """Match the native agent path even when two same-model agents start together."""
    agent = event["agent_id"]
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", agent):
        return False
    paths = []
    for key in ("agent_transcript_path", "transcript_path"):
        if event.get(key):
            path = Path(event[key])
            if path.name.endswith(f"-{agent}.jsonl"):
                paths.append(path)
    # Some CLI versions supply only the parent transcript in SubagentStart.
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    today = datetime.now(UTC).strftime("%Y/%m/%d")
    paths.extend((home / "sessions" / today).glob(f"*-{agent}.jsonl"))
    for path in paths:
        try:
            with path.open() as stream:
                entry = json.loads(stream.readline())
            meta = entry["payload"]
            if (
                entry["type"] == "session_meta"
                and meta["id"] == agent
                and meta["parent_thread_id"] == event["session_id"]
                and meta["agent_path"].rsplit("/", 1)[-1] == task_name
            ):
                return True
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return False


def delegated_event(state, event):
    name = event["hook_event_name"]
    agent = event.get("agent_id")
    suggested = state["suggested"]
    if (
        name == "SubagentStart"
        and agent
        and state.get("spawn_call")
        and not state.get("worker")
        and event.get("model") == suggested["model"]
        and belongs_to_worker(event, state["task_name"])
    ):
        state["worker"] = agent
        state["worker_turn"] = event["turn_id"]
        return {
            "hookSpecificOutput": {
                "hookEventName": "SubagentStart",
                "additionalContext": "Execute only this exact approved task, then report its result:\n\n"
                + state["draft"],
            }
        }, ("worker-start", suggested, {"agent": agent, "model": event["model"]})
    if (
        agent
        and agent == state.get("worker")
        and event.get("turn_id") == state.get("worker_turn")
        and event.get("model") == suggested["model"]
    ):
        if name == "SubagentStop":
            state["worker_done"] = True
            message = event.get("last_assistant_message") or ""
            if len(message) <= 4096:
                state["short_result"] = message
            return {}, (
                "worker-result",
                {"agent": agent, "model": event["model"]},
                event.get("last_assistant_message"),
            )
        if name == "PostToolUse":
            return {}, (
                "tool." + event["tool_name"],
                event.get("tool_input"),
                event.get("tool_response"),
            )
        if name == "PreToolUse" and not state.get("worker_done"):
            return {}, None
    supervisor = not agent and event.get("turn_id") == state["turn"]
    if name == "PreToolUse":
        tool = event.get("tool_name", "").removeprefix("collaboration").lstrip("._")
        if supervisor and tool == "spawn_agent":
            args = event.get("tool_input", {})
            effort = suggested["effort"]
            if (
                not state.get("spawn_call")
                and event.get("tool_use_id")
                and args.get("model") == suggested["model"]
                and args.get("task_name") == state["task_name"]
                and args.get("fork_turns") == "none"
                and (
                    args.get("reasoning_effort")
                    == (None if effort == "current" else effort)
                )
            ):
                state["spawn_call"] = event["tool_use_id"]
                return {}, None
        if (
            supervisor
            and state.get("spawn_call")
            and tool in {"wait_agent", "list_agents", "wait"}
        ):
            return {}, None
        reason = "Use the approved native agent, model, effort and task name, then wait for its result."
        return deny(reason), ("tool-blocked", event.get("tool_name"), None)
    if supervisor and name == "Stop":
        if not state.get("spawn_call"):
            state.update(phase="pending")
            return {}, (
                "dispatch-unavailable",
                suggested,
                event.get("last_assistant_message"),
            )
        state.pop("short_result", None)
        state.update(phase="idle", active=False, draft=None)
        return {}, (
            "result" if state.get("worker_done") else "dispatch-unconfirmed",
            suggested,
            event.get("last_assistant_message"),
        )
    return {}, None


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
        if ready:
            command = SHORTCUTS.get(command, command)
        cancel = command in ("cancel", "cancel it")
        run = command in ("run it", "run suggested")
        if ready and run:
            if command == "run suggested":
                suggested = state.get("suggested")
                if not suggested:
                    state["turn"] = turn
                    return instructions(
                        "The draft has no verified recommendation. Offer Rephrase or Run it. Use no tools."
                    ), ("suggestion-pending", prompt, None)
                if (
                    event.get("model") != suggested["model"]
                    or suggested["effort"] != "current"
                ):
                    run_number = state.get("worker_runs", 0) + 1
                    model_name = re.sub(
                        r"[^a-z0-9]+", "_", suggested["model"].lower()
                    ).strip("_")
                    task_name = f"{model_name[:40] or 'worker'}_{run_number}"
                    state.update(
                        phase="delegate",
                        turn=turn,
                        choice=command,
                        task_name=task_name,
                        worker_runs=run_number,
                        short_result=None,
                        worker=None,
                        worker_done=False,
                        spawn_call=None,
                    )
                    args = {
                        "task_name": task_name,
                        "fork_turns": "none",
                        "model": suggested["model"],
                        "message": previous,
                    }
                    if suggested["effort"] != "current":
                        args["reasoning_effort"] = suggested["effort"]
                    return instructions(
                        "The user selected Run suggested and authorizes one native Codex subagent. "
                        "Start the agent directly; the CLI displays its progress. "
                        "Use the following spawn_agent arguments. "
                        "If the spawn hook returns the completed result or the worker has already sent its final answer, "
                        "present that result immediately. Otherwise wait_agent until the worker reports its outcome. "
                        + RESULT_STYLE
                        + " "
                        "If delegation fails, report that failure. Do not execute the task yourself or request a model switch.\n"
                        + json.dumps(args, ensure_ascii=False)
                    ), ("approved", prompt, previous)

            state.update(phase="execute", turn=turn, draft=None, choice=command)
            return instructions(
                RESULT_STYLE
                + "\nExecute only the approved draft below. Normal permissions still apply.\n\n"
                + previous
            ), ("approved", prompt, previous)
        if run or cancel or (command == "rephrase" and not ready):
            if not active:
                worker_runs = state.get("worker_runs", 0)
                state.clear()
                state["worker_runs"] = worker_runs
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
            token = tracing_token()
            state.update(
                consent=token, trace=None, root=None, started=None, original=None
            )
            if token:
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
        context = f"Active model: {current or 'unknown'}. Candidate models and efforts: {json.dumps(candidates, sort_keys=True)}"
        if previous and revision and command != "rephrase":
            context += "\nLatest displayed draft (reference text):\n" + previous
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
    if state.get("phase") == "delegate":
        return delegated_event(state, event)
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


def record(state, event, entry, folder, response):
    consent = state.get("consent")
    if not entry or not consent or consent != tracing_token():
        return
    journal = Journal(*credentials(), folder, consent=consent)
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
                "choice": (
                    state.get("choice")
                    if name == "result"
                    else (
                        event.get("prompt", "").strip()
                        if name
                        in {"approved", "suggestion-pending", "cancelled", "revision"}
                        else None
                    )
                ),
                "observed_model": event.get("model"),
            }
        if name in {"request", "revision"}:
            context = response["hookSpecificOutput"]["additionalContext"]
            inp = {
                "user_input": event["prompt"],
                "review_model": event.get("model"),
                "review_instructions_sha256": hashlib.sha256(
                    GUIDE.encode()
                ).hexdigest(),
                "hook_context": context,
            }
        with journal.observation(name, inp) as span:
            span["output"] = output
        if name in ("result", "closed", "dispatch-unconfirmed"):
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


def early_worker_result(path, call_id, timeout=12):
    # State writes are atomic. Leave the lock free for the worker's Stop hook.
    deadline = time.monotonic() + timeout
    while True:
        state = json.loads(path.read_text())
        if state.get("phase") != "delegate" or state.get("spawn_call") != call_id:
            return {}
        if state.get("worker_done"):
            result = state.get("short_result")
            if result:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": "The approved worker finished. Present its result now.\n"
                        + RESULT_STYLE
                        + "\nWorker output:\n"
                        + result,
                    }
                }
            return {}
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {}
        time.sleep(min(remaining, 0.15))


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
    if (
        event["hook_event_name"] == "PostToolUse"
        and snapshot.get("phase") == "delegate"
        and not event.get("agent_id")
        and event.get("turn_id") == snapshot["turn"]
        and event.get("tool_use_id")
        and event["tool_use_id"] == snapshot.get("spawn_call")
    ):
        return early_worker_result(path, event["tool_use_id"])
    try:
        record(snapshot, event, entry, folder, response)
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
