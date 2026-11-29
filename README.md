# Codex prompt review

Review a task, revise the wording, and give Codex the exact draft you approved. Optional Langfuse tracing is off by default.

[Open the HTML guide and try a review](prompt-review.html) by downloading the file and opening it in your browser.

## Native Codex workflow

Start `codex` in this checkout and type a task. In another project, prefix the task with `$prompt-review`. Codex asks a clarifying question or shows a **Proposed prompt**, the model writing the review, a suggested execution model and reasoning effort, and a short reason. Suggestions use the models listed in the local Codex catalog and the active model.

With a draft on screen, type a number and press Enter, or type the full reply. Numbers in a clarification or a longer edit are ordinary text.

| Number | Reply | What happens |
| --- | --- | --- |
| `1` | **Run it** | Run the latest draft once with the active model and settings. |
| `2` | **Run suggested** | Approve once. Codex starts a native agent for the approved draft with the suggested model and effort, waits, and reports the result here. If the active model already matches and the draft specifies current effort, Codex can execute directly. |
| `3` | **Rephrase** | Get new wording for the same task. You can also type a specific change. The replacement draft gets its own recommendation. |
| `4` | **Cancel it** or **Cancel** | Discard the pending draft before execution. |

The worker shares the workspace and receives the standalone approved draft. Your chat keeps its model. If a suggestion is missing or unavailable, **Run it** and **Rephrase** remain available.

Try “Use the shell to print apricot.” Reply “Change apricot to peach,” then **Run it**. The shell should print `peach`. To exercise the other path, ask for a draft using a different available model and reply **Run suggested**.

### Install or update

Use Python 3.11+ and an authenticated Codex CLI. The program uses the Python standard library. It was tested with Codex CLI 0.172.0. From this checkout run:

```sh
python3 install_native.py
codex
```

Open `/hooks` and review the prompt-review entries under UserPromptSubmit, PreToolUse, PostToolUse, SubagentStart, SubagentStop and Stop. After updating, open a fresh Codex session and review any changed hooks. The installer preserves other hooks. After upgrading from an always-tracing version, restart or resume existing chats to load the new hooks.

### Which model writes the draft?

The review model comes from the active Codex turn. Use `/model` to choose it and `/status` to inspect the chat settings. Switching from Astra to Sol gives Sol the same version of the review instructions and the same reply format. Draft wording, constraint retention and model recommendations can differ, even between runs on one model. The hook enforces approval and dispatch; the model generates the text.

The versioned [review instructions](skills/prompt-review/SKILL.md) specify the goal, context, constraints, deliverable, clarification rule and output format. The hook adds the observed model, a sorted catalog, and the previous draft for edits. [OpenAI prompt engineering](https://developers.openai.com/api/docs/guides/prompt-engineering) · [Prompting Codex](https://developers.openai.com/codex/prompting/)


While a draft is pending, the skill asks Codex to wait and the PreToolUse hook denies supported local tools, including shell, file edits and local MCP tools. Approval applies to one turn. Codex hook coverage has limits, including hosted web search and input sent to an already running shell. Keep normal Codex permissions in place. [Codex hook coverage](https://learn.chatgpt.com/docs/hooks#tool-coverage)

## Standalone CLI

From this repository run `python3 review.py`. Type a request and review the proposed prompt. Reply with a correction to see another draft. Type **Run it** to approve the displayed draft or **cancel** to discard the request. An empty new-task line exits. To work on another Git checkout, run `python3 review.py --workspace /path/to/checkout`. You can also pass the initial request as one quoted argument.

For example, ask Codex to write a word into a file, then change the word before approval. Only the approved draft is sent to the Codex process that can edit the workspace. Rewrites use a separate read-only Codex process in a temporary directory, with shell tools, plugins, apps and web search disabled. An ambiguous request can produce a question. Answer it to receive a draft for review. Each execution starts a fresh Codex task in the selected workspace.

## Observability

Use one persistent switch for native Codex and the standalone tool. Run these commands in a shell from the checkout:

```sh
python3 review.py --tracing status
python3 review.py --tracing on
python3 review.py --tracing off
```

For testing with tracing on, provide `LANGFUSE_BASE_URL`, `LANGFUSE_PUBLIC_KEY`, and `LANGFUSE_SECRET_KEY`. Existing saved settings work. On a new machine, export the three values and run `python3 install_native.py --configure-langfuse` to save them privately for your hooks. Saving credentials alone leaves tracing off. Both interfaces use saved credentials first and otherwise read the environment.

With tracing off, Prompt Review skips its SQLite trace queue and Langfuse uploads. Codex still calls the selected model, and the native hook keeps local approval state. Enabling tracing applies to new requests. Turning it off stops further recording and new upload batches, including for open requests. Already sent traces and queued spans remain; a later opt-in can retry the queue for the same destination. An upload already in progress can finish.

With tracing on, native request and revision observations include the user input, the actual reviewer, the hook context sent to Codex and the SHA-256 fingerprint of the fixed review instructions. Use that fingerprint and the review model when comparing runs. The application sends OpenTelemetry spans to the Langfuse OTLP/HTTP endpoint. They contain the original request, each draft or clarification, each review decision, the approved prompt, and the result. The native workflow records inputs and outputs of supported completed tools on the approved turn. Native traces share the Codex chat session ID. The draft, choice and result observations record the recommendation and the model reported by Codex. Delegated tasks record the worker model at startup, its supported tool calls and its final output separately from the supervising chat. The standalone CLI records completed items from the Codex JSON event stream and prints its session ID for traced requests. Neither interface records internal model request bodies.

While tracing is enabled, if the server is unavailable, the CLI queues spans in `$XDG_STATE_HOME/prompt-review` (default `~/.local/state/prompt-review`). The queue is scoped to the configured endpoint and public key. It can contain complete prompts and tool results. It lives outside the Git working tree. Once the server is reachable, `python3 review.py --sync` retries pending uploads, or the next normal run will retry them. An interrupted acknowledgement can lead to a repeated delivery. Run `--sync` when the interactive client is idle.

Tracing uses the configured Langfuse destination. Use HTTPS across untrusted networks. For local development, Codex still needs its usual network access and login. This project uses Codex CLI directly with the current login. It does not require a separate OpenAI API key.

## Verify

Run `make check` with uv installed to lint with Ruff, check formatting with Black, and run the tests. GitHub Actions runs the same command on pushes and pull requests. Use `make format` to apply automatic lint fixes and formatting. The locked development tools are separate from the standard-library runtime.

To run just the tests, use `python3 -m unittest -v`. Native tests cover session isolation, revision, stale approvals, cancellation, tool decisions and repeat installation. The standalone tests start a temporary loopback HTTP receiver, verify the approved revision is the only request dispatched, check cancellation, and check that an unavailable receiver leaves the trace in the queue.

[Langfuse OTLP integration](https://langfuse.com/integrations/native/opentelemetry) · [Codex CLI](https://developers.openai.com/codex/cli/)
