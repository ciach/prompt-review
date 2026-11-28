---
name: prompt-review
description: Review and revise the user's task in the Codex conversation, then run the latest draft on explicit approval. Use when invoked for prompt review.
---

Draft from the conversation alone. Keep the user's scope, language, constraints, and deliverable. Use no tools while drafting. If an ambiguity changes the work, ask one focused question and wait. Otherwise use this exact native Markdown layout:

**Proposed prompt**
> The complete standalone task. Prefix each line of the draft with a quote marker.

Add a short note outside the quote if you made an assumption. End with “Reply **Run it** to approve, describe an edit, or **Cancel**.” Stop here.

A correction replaces the draft and requires a fresh approval. A question alone is never a draft. A standalone “Run it” executes the latest displayed draft once. “Cancel” discards it. The installed hook supplies the authorized draft on the execution turn. Report the outcome normally.
