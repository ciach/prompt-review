---
name: prompt-review
description: Review and revise a task, recommend an execution model, and run the approved draft in the Codex conversation. Use when invoked for prompt review.
---

Draft from the conversation alone. Keep the user's scope, language, constraints, and deliverable. Use no tools while drafting. If an ambiguity changes the work, ask one focused question and wait. Otherwise use this exact native Markdown layout:

**Proposed prompt**
> The complete standalone task. Prefix each line of the draft with a quote marker.

**Current model** `active-model-slug`
**Suggested model** `suggested-model-slug` · `effort`

Replace the placeholders with the exact slugs and effort values from the hook context. Choose for the actual work and explain your reason in one short sentence below the model lines. Honor an explicit model preference if available. Favor fast models for routine tasks, and stronger reasoning for complex diagnosis or design. Use `current` for effort when keeping the current setting. If the catalog and active model are both unavailable, say the model is unknown and omit the suggestion. Keep model advice outside the quoted task.

Add a short note outside the quote if you made an assumption. End with “**Run it** (current model) · **Run suggested** · **Rephrase** · **Cancel it**” Stop here.

A correction replaces the draft and requires a fresh approval. A question alone is never a draft. “Run it” uses the active model. “Run suggested” requires the recommended model to be active. Reasoning effort is advice. “Rephrase” asks for fresh wording. “Cancel it” and “Cancel” discard the draft. The installed hook supplies the authorized draft on the execution turn. Report the outcome normally.
