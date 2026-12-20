# Release procedure

Harness is open source under the MIT License.

1. Run the unit suite on supported Python versions. CI must pass on Linux and macOS.
2. Build wheel and source archives with `python -m build` from the intended commit.
3. Run `python scripts/audit_release.py dist/*`. Review its output and inspect the
   file inventory. This heuristic is a supplementary check, not proof of absence
   of all confidential content.
4. Run `python scripts/smoke_wheel.py dist/*.whl`. This installs into a new virtual
   environment and checks packaged resources outside the source checkout with an
   isolated user home. Dependency installation requires package-index access.
5. Confirm `THIRD_PARTY.md` reflects bundled resources and dependencies.
6. Commit the reviewed sources, push, tag the version, and
   create a GitHub release with the wheel and source archive attached.
   State which native CLI integrations were manually exercised and which were
   validated only with fixtures. Do not imply live integration coverage from unit
   tests or a configuration-only smoke check.

CI uploads build artifacts for inspection. It does not publish a release or change
repository visibility. Action revisions are pinned to immutable upstream commits;
review upstream releases before updating them.

