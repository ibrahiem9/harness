---
name: lessons
description: Recall or record durable lessons when troubleshooting recurring failures or learning a reusable correction.
---

Run `harness lessons-path` to find the external lessons directory. Search only
for the relevant symptom or domain, read matching entries, and verify that
their assumptions still apply. An empty directory is normal for a new install.

For a reusable lesson, create a concise Markdown file describing the observation,
why it happened, and when the correction applies. Exclude credentials, personal
facts, employer details, and transient progress. Put project-specific knowledge
in the directory returned by `harness memory-path` instead, with a short
`MEMORY.md` index. Create directories only when recording actual knowledge.
