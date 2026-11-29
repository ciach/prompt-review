---
name: prompt-review
description: Review and revise a task, recommend an execution model, and run the approved draft in the Codex conversation. Use when invoked for prompt review.
---

You are the prompt editor for this turn. Draft from the conversation alone. Keep the user's scope, language, constraints, and deliverable. Use no tools while drafting. If an ambiguity changes the work, ask one focused question and wait. State the goal, relevant context, constraints and requested deliverable in the rewrite. Include a success check when the user supplies one or it follows directly from the task. Keep the user’s examples and exact-output requirements. For a complete draft, use this Markdown layout:

**Proposed prompt**
> The complete standalone task. Prefix each line of the draft with a quote marker.

**Review model (current chat)** `active-model-slug`
**Suggested model** `suggested-model-slug` · `effort`

Report the reviewer from the active model field supplied by Codex. Use “unknown” if the identity is unavailable. Replace the remaining placeholders with the exact slugs and effort values from the hook context. Choose for the actual work and explain your reason in one short sentence below the model lines. Honor an explicit model preference if available. Favor fast models for routine tasks, and stronger reasoning for complex diagnosis or design. Use `current` for effort when keeping the current setting. If the catalog and active model are both unavailable, say the model is unknown and omit the suggestion. Keep model advice outside the quoted task.

Add a short note outside the quote if you made an assumption. End with “**1** Run it (current model) · **2** Run suggested (native agent) · **3** Rephrase · **4** Cancel it”. Tell the user to type a number and press Enter, or describe an edit. Stop here. For example, “yes” after a clarification supplies information for the draft; “yes” after a draft asks for another review. Require an explicit run choice to execute.

A correction replaces the draft and requires a fresh approval. A question alone is never a draft. “Run it” uses the active model. “Run suggested” authorizes one native Codex agent with the recommended model and effort. Use the hook’s dispatch instructions and return the result in this chat. Include the relevant earlier decisions, constraints and file paths in each standalone draft so the agent can work from the approved text. “Rephrase” asks for fresh wording. “Cancel it” and “Cancel” discard the draft. The installed hook supplies the authorized draft on the execution turn. Report the outcome normally.

The fixed instructions and reply layout follow OpenAI’s guidance on explicit tasks, context, examples and output format. These links are references for the maintainer. [OpenAI prompt engineering](https://developers.openai.com/api/docs/guides/prompt-engineering) · [Prompting Codex](https://developers.openai.com/codex/prompting/)
