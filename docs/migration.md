# Migrating from older versions

Back up both the old configuration and its receipt/backups before cutover. Keep
source directories until installation, resume, and uninstall have been verified.
Migration previews are read-only; add `--apply` after reviewing the listed paths.

## Existing harness-cli package installation

Upgrade the package from `ibrahiem9/harness`. Existing XDG configuration, sessions,
and `HARNESS_HOME` overrides retain their locations. Import the old package
ownership receipt before reinstalling integrations:

```sh
harness migrate-receipts --from ~/.local/state/harness/installations.json
harness migrate-receipts --from ~/.local/state/harness/installations.json --apply
harness install codex --dry-run
harness install codex
```

The importer reads package before/after snapshots and checkout granular receipts,
retains original restore content, archives the source receipt, and leaves original
backups untouched. Incompatible ownership claims fail before changing the new
receipt. Repeating an unchanged receipt import does nothing. Do not import a
changed old receipt after cutover; reconcile competing ownership first.

Old chat sessions without a saved profile resume as native. Changing the global
active profile never changes the provider pinned to an existing session.

## Checkout installation

The old checkout used `HARNESS_HOME` as a source root and stored installation
state under the data directory. The package uses it as a **configuration root**.
Unset a checkout-valued `HARNESS_HOME` before migrating, or choose a separate
configuration destination. Preview both configuration and receipt imports:

```sh
harness migrate --from /path/to/old/harness --receipt ~/.local/share/harness/installation.json
harness migrate --from /path/to/old/harness --receipt ~/.local/share/harness/installation.json --apply
harness install codex --dry-run
harness install codex
```

Configuration migration requires an empty destination, copies only selected
configuration/assets, rejects symlinks, and preserves source files. It does not
copy secrets; keep the existing secrets file in its configured location or move
it deliberately with mode `600`. It does not rewrite text or infer private
knowledge ownership. Checkout `config.yaml` overlays stored outside the source
must be retained in the new config directory explicitly. If the destination is
already populated, retain it and use `migrate-receipts` for ownership only.

To relocate package sessions, add `--state-from /old/state/harness`. This copies
chat sessions, handoffs, and the active selection, preserves originals, and
refuses conflicting destination files. Source native CLI transcripts remain in
their native locations; they must stay available for native resume.

Imported checkout receipts may own executable links and a shell block. The next
installation previews retirement of unchanged checkout links and the unchanged
shell block. Replaced uv/pipx executables and later shell additions are preserved;
modified legacy blocks are reported for explicit reconciliation. Original receipt
metadata remains archived. The package installer never claims package-manager
executables.

## Project memory and lessons

Canonical hashed paths from the checkout remain valid when their data directory
is unchanged. Legacy name-only/slug memory requires an explicit identity map:

```json
{
  "/path/to/legacy/memory/old-slug": "/actual/project/root"
}
```

Pass this file as `--memory-map mapping.json` to configuration migration. The
migration copies knowledge into each canonical project store, never overwrites
different knowledge, and never infers ownership from a parent path or repository
name. Sources remain available for inspection. For an existing package configuration, migrate knowledge independently:

```sh
harness migrate-knowledge --memory-map mapping.json --lessons-from /old/lessons
harness migrate-knowledge --memory-map mapping.json --lessons-from /old/lessons --apply
```

This copies lessons into the directory printed by `harness lessons-path` and
explicitly mapped project memory into hashed stores. Different existing content
causes a conflict before any copies; original knowledge remains untouched.

Memory synchronization is optional. `memsync --map mapping.json --check` uses a
separate list format:

```json
[{"project": "/actual/project/root", "directory": "/explicit/external/memory"}]
```

Without `--check` it copies missing files in either direction. Different versions
are reported as conflicts, not selected by timestamp. It never propagates
deletions. To enable automatic sync, set `memory.sync: true` and the same list in
`memory.mappings` in local configuration. Without these, no sync occurs.
