# Codex prompt review

Review a task, revise the wording, and give Codex the exact draft you approved. Each request has one Langfuse trace. Requests entered during the same interactive run share a Langfuse session.

## Run

Use Python 3.11+ and an authenticated Codex CLI. The program uses the Python standard library. It was tested with Codex CLI 0.172.0. Set the following environment variables from your Langfuse project or secret manager.

| Variable | Value |
| --- | --- |
| `LANGFUSE_BASE_URL` | Your Langfuse host, including the scheme |
| `LANGFUSE_PUBLIC_KEY` | Project public key |
| `LANGFUSE_SECRET_KEY` | Project secret key |

From this repository run `python3 review.py`. Type a request and review the proposed prompt. Reply with a correction to see another draft. Type **Run it** to approve the displayed draft or **cancel** to discard the request. An empty new-task line exits. To work on another Git checkout, run `python3 review.py --workspace /path/to/checkout`. You can also pass the initial request as one quoted argument.

For example, ask Codex to write a word into a file, then change the word before approval. Only the approved draft is sent to the Codex process that can edit the workspace. Rewrites use a separate read-only Codex process in a temporary directory, with shell tools, plugins, apps and web search disabled. An ambiguous request can produce a question. Answer it to receive a draft for review. Each execution starts a fresh Codex task in the selected workspace.

## Observability

The application sends OpenTelemetry spans to the Langfuse OTLP/HTTP endpoint. They contain the original request, each draft or clarification, each review decision, the approved prompt, and the result. Completed items from Codex's JSON event stream include tool inputs and outputs exposed by the CLI. The trace list in Langfuse can be filtered by the session ID printed at startup. This captures what the review CLI receives from Codex. Model requests internal to Codex are outside this trace format.

If the server is unavailable, the CLI queues spans in `$XDG_STATE_HOME/prompt-review` (default `~/.local/state/prompt-review`). The queue is scoped to the configured endpoint and public key. It can contain complete prompts and tool results. It lives outside the Git working tree. Once the server is reachable, `python3 review.py --sync` retries pending uploads, or the next normal run will retry them. An interrupted acknowledgement can lead to a repeated delivery. Run `--sync` when the interactive client is idle.

Tracing uses the configured Langfuse destination. Use HTTPS across untrusted networks. For local development, Codex still needs its usual network access and login. This project uses Codex CLI directly with the current login. It does not require a separate OpenAI API key.

## Verify

Run `python3 -m unittest -v`. The tests start a temporary loopback HTTP receiver, verify the approved revision is the only request dispatched, check cancellation, and check that an unavailable receiver leaves the trace in the queue.

[Langfuse OTLP integration](https://langfuse.com/integrations/native/opentelemetry) · [Codex CLI](https://developers.openai.com/codex/cli/)
