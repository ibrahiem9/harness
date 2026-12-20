# Third-party material

Harness is released under the MIT License (see `LICENSE`), free for anyone to use,
modify, and redistribute. That license covers the original work in this
repository. It does not cover the third-party skills listed below, which remain
the work of their authors under their own licenses.

## Third-party skills in `library/`

These skills were written by other people. They are included, with their
original text (lightly modified where noted), so they can be used as part of this
open-source harness. Full license texts are in [`library/LICENSES/`](library/LICENSES/).

| Skills | Author | Upstream | License |
| --- | --- | --- | --- |
| `caveman`, `design-an-interface`, `domain-model`, `domain-modeling`, `edit-article`, `git-guardrails-claude-code`, `github-triage`, `grill-me`, `grill-with-docs`, `grilling`, `improve-codebase-architecture` (modified), `migrate-to-shoehorn`, `obsidian-vault`, `prd-to-issues`, `prd-to-plan`, `prototype`, `request-refactor-plan`, `research`, `scaffold-exercises`, `setup-pre-commit`, `tdd`, `teach`, `to-issues` (modified), `to-prd`, `triage-issue` (modified), `ubiquitous-language`, `wayfinder`, `write-a-prd`, `write-a-skill`, `zoom-out` | Matt Pocock | [mattpocock/skills](https://github.com/mattpocock/skills) | MIT |
| `animate`, `animate-expo`, `animation-vocabulary`, `apple-design`, `ask-sonner`, `emil-design-eng`, `emil-prototype` (renamed), `find-animation-opportunities`, `improve-animations`, `pick-ui-library`, `review-animations`, `write-swift` | Emil Kowalski | [emilkowalski/skills](https://github.com/emilkowalski/skills) | MIT |
| `autoresearch` | luiscantero (GitHub, Inc. collection), after Andrej Karpathy's autoresearch | [github/awesome-copilot](https://github.com/github/awesome-copilot) | MIT |
| `web-research` (modified) | LangChain, Inc. | [langchain-ai/deepagents](https://github.com/langchain-ai/deepagents) | MIT |
| `skypilot` (older, unmodified revision) | The SkyPilot authors | [skypilot-org/skypilot](https://github.com/skypilot-org/skypilot) | Apache-2.0 |

The `git-guardrails` hook (`hooks/pre-tool-use/git-guardrails.sh` and its packaged
copy) is adapted from Matt Pocock's `git-guardrails-claude-code` skill (MIT).

The `tdd`, `research`, and `write-a-prd` skills are also bundled in the Python
package (`src/harness_cli/resources/library/`); the same attribution and license
apply there.

`excalidraw-diagram` is a Git submodule pointing at
[coleam00/excalidraw-diagram-skill](https://github.com/coleam00/excalidraw-diagram-skill);
its contents are not part of this repository.

All other skills in `library/` are original work covered by this repository's
MIT License.

### Not to be commercialized

This project includes these third-party skills only for use as part of this
open-source harness, and asks that they not be commercialized through it: please
don't sell them or package them into a paid product or service from this
repository. Your legal rights in each skill come from its author's license above.
If you want to use one outside this harness, get it from the original author.
If you are an author and want your work credited differently or removed, open an
issue.

## Dependencies

Runtime dependencies are installed separately: PyYAML (MIT) and tomlkit (MIT).
Agent CLIs, optional bridges, and externally installed skills are separate
projects under their own terms.
