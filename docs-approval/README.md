# Docs approval status

Posts a `docs-approval` commit status on every docs pull request, on the head commit. This first slice has no approval rules. The status is always green and informational. It proves that the status follows pushes, label changes, and review events, for same-repo and fork PRs. It also records whether the PR author is a docs team member, so later slices can build rules on it. Tracking issue: [elastic/docs-eng-team#1341](https://github.com/elastic/docs-eng-team/issues/1341).

## How it works

No GitHub App is used. The status comes from the workflow token with `statuses: write`.

| Event | Where it runs | What it does |
| --- | --- | --- |
| `pull_request_target`: opened, synchronize, reopened, labeled, unlabeled, ready_for_review | Default branch | Runs [`docs-approval.yml`](../.github/workflows/docs-approval.yml). |
| `pull_request_review`: submitted, dismissed | PR merge ref | `docs-approval-review.yml` does nothing and holds no token. Its completion starts the next row. |
| `workflow_run` after "Docs approval review" | Default branch | Finds the PR and runs the same reusable workflow. |
| `workflow_dispatch` with `pr-number` | Chosen ref | Replays one PR by number. |

Why this shape:

- `pull_request_target` has no review activity types. `pull_request_review` runs from the PR merge ref and gets no OIDC token for fork PRs, so it cannot hold a token. It hands off to a `workflow_run` workflow that runs from the default branch.
- A check run from a `workflow_run` job attaches to the default branch commit. A commit status on the PR head SHA is the only verdict that shows on the PR.
- The review workflow does not pass the PR number in an artifact, because a PR can change that workflow. The status workflow finds the PR from `workflow_run` fields that GitHub sets: `pull_requests` for same-repo PRs, and a lookup by head repository and branch for forks.

The reusable workflow never checks out or runs PR code. It reads PR metadata through the API. The Python script runs from a pinned docs-actions checkout and has no token.

## Docs team membership

The workflow checks whether the PR author belongs to the `docs` team of the `elastic` org (child teams count). It records `true`, `false`, or `unknown` in `decision.json` and the job summary. `unknown` means no token or no readable team, and it is never treated as `false`. Bot logins are `false`.

The check needs a token with `members: read`. Pass a token policy name in `token-policy`. The policy lives in `elastic/catalog-info` and is bound to the caller workflow on the default branch. The token is minted after the PR metadata is read and goes only to the membership step. Without a policy, the status still posts and membership is `unknown`.

## Set up a repository

```bash
base=https://raw.githubusercontent.com/elastic/docs-actions/v1/docs-approval
mkdir -p .github/workflows
curl -sSL "$base/docs-approval.yml" -o .github/workflows/docs-approval.yml
curl -sSL "$base/docs-approval-review.yml" -o .github/workflows/docs-approval-review.yml
```

Then register a token policy bound to `<org>/<repo>/.github/workflows/docs-approval.yml@refs/heads/main` with `members: read`, and set its name in `token-policy`. Policies bind to the `main` ref only. A PR that targets another base branch records the membership as `unknown`.

Do not add a `paths` filter or a job-level `if` to the status job. A filtered workflow leaves a required status pending, and a skipped job counts as a success.

## Modes

`mode` comes from the repository variable `DOCS_APPROVAL_MODE`: `dry-run` or `enforce`. Unset or empty means `dry-run`. In this slice both modes post the same green status, and the job summary and the `docs-approval` artifact (`decision.json`, kept 7 days) show the mode. Later slices use the mode to decide whether a rule can fail the status.

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `pr-number` | empty | PR to evaluate. Must match `^[0-9]+$`. Empty uses the triggering event. |
| `mode` | empty | `dry-run` or `enforce`. Empty means `dry-run`. |
| `token-policy` | empty | Vault role that grants `members: read`. Empty skips the membership lookup. |
| `docs-team` | `docs` | Slug of the team that counts as the docs team. |

## Tests

```bash
cd docs-approval && python3 -m unittest test_approval -v
```
