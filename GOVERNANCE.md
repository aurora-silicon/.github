# Governance

Aurora Silicon is run by its **Owners**, Ryan Murray ([@RyanTheTide](https://github.com/RyanTheTide)) and Dj ([@DjDeveloperr](https://github.com/DjDeveloperr)). They decide policy, cut releases, and own repository settings and rulesets.

| Role | Who | May |
| --- | --- | --- |
| Owner | Ryan, Dj | everything; alone cut `v*` releases and hotfixes, change settings, rulesets, secrets and access |
| Core | `core` team | review, approve and merge PRs that meet the merge policy on every product repo (the website: its designated owners); triage; run workflows; run the stable gate |
| Maintainer | `maintainers` team | review, approve and merge PRs that meet the merge policy on every repo; triage; push `feat/` `fix/` `wip/` branches; run workflows |
| Repo team | one team per distribution, project or component | the same as a Maintainer, on its own repos only |
| Contributors team | `contributors` team | develop on the shared repos: push `feat/` `fix/` `wip/` branches, open PRs, review, re-run CI, request lab rows; **do not merge** into default branches (a PR needs a code owner's approval before anyone can merge it; exceptions are listed in `access-tiers.md`) |
| Outside contributor | everyone | open issues and PRs from a fork |

Approvals from the teams in a repo's CODEOWNERS are the ones that unlock a merge. Nobody merges their own PR without a non-author review, merges runtime code without a hardware row, pushes to a default branch, or moves a release tag. Which team holds which role on which repository: [`policy/access-tiers.md`](https://github.com/aurora-silicon/agent-guidelines/blob/main/policy/access-tiers.md). How to review and merge: the [handbook](https://github.com/aurora-silicon/agent-guidelines/blob/main/policy/review-and-merge-handbook.md).

The full text, including exactly what GitHub enforces and what is policy only, is [`policy/governance-and-roles.md`](https://github.com/aurora-silicon/agent-guidelines/blob/main/policy/governance-and-roles.md). The merge gate is [`policy/merge-policy.md`](https://github.com/aurora-silicon/agent-guidelines/blob/main/policy/merge-policy.md); branches and releases are [`policy/branching-and-releases.md`](https://github.com/aurora-silicon/agent-guidelines/blob/main/policy/branching-and-releases.md).

Policy changes: open a PR against [`aurora-silicon/agent-guidelines`](https://github.com/aurora-silicon/agent-guidelines). An Owner merges them.

## CODEOWNERS

GitHub has no organisation-wide CODEOWNERS file; each repository carries its own `.github/CODEOWNERS`. It does two jobs:

1. **Routing, and whose approval counts.** The default line lists `@aurora-silicon/core`, plus the repo's own team (for example `* @aurora-silicon/fedora @aurora-silicon/core`) or `@aurora-silicon/maintainers` on the main shared repos. It requests a review from the teams that merge, and with "require review from code owners" on in the default-branch ruleset, any **one** approval from any of these teams satisfies it. Area lines may add reviewers who know the code (for example GPU paths), but always keep the teams of the default line, so routing never turns into a two-person gate.
2. **Core or Owner review for files that affect everyone.** `@aurora-silicon/core` is on every line. Later, more specific lines (the last match wins) give `@aurora-silicon/core @RyanTheTide @DjDeveloperr` the paths a repo team can't approve alone: `.github/` (workflows, templates, CODEOWNERS itself), release and packaging workflows, the default build configuration (kernel: `arch/arm64/configs/aurora_defconfig`), `RELEASES.md`, `CONTRIBUTING.md` and other policy text.

Owners and Core bypass code-owner review only through a pull request, when the merge policy holds. Do not list a team or person who lacks write access: GitHub ignores them. `tools/gh-access-apply.sh` in agent-guidelines applies the rulesets; the CODEOWNERS file is added by a normal PR.
