# Issue worker adapters

Harness selects an adapter independently from a model. Dependency ordering,
context snapshots, worktree scopes, required checks, repair limits, reconciliation
and completion remain in the issue controller. Changing adapters cannot replace
verification evidence with a worker's assertion.

```sh
harness issues adapters
harness issues plan brief.md --output issues.json --worker codex --model gpt-6.1-sol --authorize
harness issues run issues.json --worker codex --model gpt-6.1-sol --authorize
```

`--worker` defaults to `codex` for compatibility. New runs save the adapter with
immutable authorization; old saved runs without that field retain Codex. Resume
has no model or adapter override. Sessions cannot cross issues, adapters or models.
A new adapter/model selection requires a new authorized run. Unknown selections
are rejected; known unavailable routes pause explicitly. There is no fallback.

## Support and evidence

| Adapter | State | Evidence / blocking requirement |
| --- | --- | --- |
| Codex | Existing native subscription route | Historical live smoke is recorded in `issues-live-validation.json`; runtime protocol, account, included-usage and permission checks still apply. |
| Claude | Experimental transport; production inference blocked | Fixture-tested native-login preflight, schema transport, Harness repository proposals, cancellation, timeouts and stable-session recovery. Included-only usage permission and managed-policy isolation are unverified. Claude Code is unavailable in this development environment. |
| DeepSeek | Unsupported for issues | Existing managed/custom-provider support does not establish issue execution or included subscription allowance. API billing is outside the authorized policy. |
| Grok | Unsupported for issues | Neither the Cursor route nor a direct API route has passed issue capability/acceptance testing. API billing is outside the authorized policy. |

The policy is **included subscription usage only**. No API billing, paid extra
usage, automatic credits or provider switching is authorized. Native login alone
does not establish that policy. Claude deliberately refuses inference even if
login succeeds until its missing guarantees can be checked.

Claude's proposed transport uses native tools disabled and a neutral, private
working directory. Read/list/search/patch requests go through Harness's bounded
repository tools. Native session directories persist across restarts and bind
the session UUID to the model and worktree. Required checks run separately in the
controller. Tool proposals are fixtures until the production preflight is proven.
Claude's [CLI reference](https://code.claude.com/docs/en/cli-reference) describes
safe/restricted modes; [settings documentation](https://code.claude.com/docs/en/settings-reference#disableallhooks)
explains why ordinary session settings cannot disable managed hooks. These flags
alone do not establish sufficient isolation.

## Contract for another model/client

`harness_cli.issues_contract.IssueWorker` describes the interface. `run` receives
the exact worktree, explicit model, sandbox, serialized issue/context/scope and
authorization, timeout, optional prior session, durable session callback and
cancellation predicate. The callback must succeed before inference or effects.
Implement `cancel()` to stop active work and descendants. Check capabilities,
native credentials, included allowance, permissions and exact model; fail closed
when a required capability is unknown. Report sanitized failures using
`IssueWorkerError` categories `auth`, `quota`, `unsupported`, `approval`,
`cancelled`, `timeout`, or `failed`.

Return the core JSON schema (`summary`, `decisions`, `unresolved`, `followups`,
`acceptance`) plus `status: completed` and the checkpointed `thread_id`. Optional
metadata, lifecycle, quota and measured usage must be bounded JSON. Unknown usage
stays null/absent. Harness independently computes changed paths, validates the
response again before saving it, executes checks, and binds evidence to the tree.
The worker's acceptance assessment is required but never sufficient.

Local adapter packages can expose a zero-argument factory using Python package
entry points:

```toml
[project.entry-points."harness.issue_workers"]
my-client = "my_package.issue_worker:create_worker"
```

Select it explicitly with `--worker my-client`. Listing only reads package
metadata; only the selected factory is loaded. Built-in names cannot be replaced,
duplicate names fail, and malformed interfaces fail without fallback. Installed
extensions are trusted local code, responsible for enforcing the same native
auth/usage/isolation preflight. They are listed as unverified and are not certified
by installation or a model name.

## Acceptance and verification compatibility

Run the shared transport acceptance suite and adapter unit tests:

```sh
env -u HARNESS_STATE_DIR python -m unittest discover -s tests -p 'test_issues*.py' -v
```

The shared suite exercises actual adapter run/parse paths using scripted
transports, with real controller verification. Certification requires implementation,
failed-check repair, dependency blocking, cancellation, interruption reconciliation,
and honest missing-auth/quota behavior. Fixture success does not certify a live
client, account, model or operating system. Record bounded opt-in live evidence
separately, including exact client/model versions and all unavailable scenarios.

Go/Postgres verification compatibility remains a separate workstream. This change
does not broaden runtime paths, grant network/database access, install tools or
alter the verifier. Every adapter uses the same saved verification argv and
isolated snapshots. Missing runtimes and services must fail explicitly; worker
selection cannot skip a check. Go and psql are absent in this development shell,
so this change supplies no new Go/Postgres integration or remote CI evidence.
The existing CI suite covers controller and package checks; it is not live
provider certification. Required CI evidence must still be obtained for a target
project before claiming compatibility.
