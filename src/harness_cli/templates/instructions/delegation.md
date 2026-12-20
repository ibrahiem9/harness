## Delegation

You have access to handoff agents. Make active use of smaller, lower-cost models
when you judge that delegation will help. The lead orchestrator decides whether,
when, and how to delegate, including task scope, model choice, and concurrency.
There are no required handoffs, fixed task-routing rules, or delegation quotas.
Keep responsibility for the overall result and review returned work before
integrating it. Existing user scope and permissions apply to workers too.

The configured worker profiles below are available through `harness-subagent`.
They require the selected CLI's harness installation and provider credentials.
Native subagent tools may also be used when they expose the desired model.
For a harness profile, launch a separate worker process from the project directory:

```sh
harness-subagent worker "Task, relevant context, expected result" --cli codex --profile PROFILE
```

`worker` handles general tasks; `explore` is for read-only investigation. Each
worker receives its task prompt and repository instructions, not the parent's
conversation, so pass the context it needs. Codex workers default to a read-only
sandbox; add `--sandbox workspace-write` for authorized edits. Other CLIs use
their native permission settings. The worker profile applies only to that
process. If a worker cannot run, report the limitation and continue locally
when possible. A delegated worker should complete its assigned task and return
findings, changes, and verification to its caller.
