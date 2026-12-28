# Docs approval status

Posts a `docs-approval` commit status on every docs pull request, on the head commit. The status is always green and informational. It follows pushes, label changes, and review events, for same-repo and fork PRs. It records whether the PR needs a docs approval and why, in the job summary and in a `docs-approval-result` artifact (`docs-approval-result.json`). It does not count approvals yet. Tracking issues: https://github.com/elastic/docs-eng-team/issues/1341 and https://github.com/elastic/docs-eng-team/issues/1342.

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

## When a docs approval is needed

A PR needs a docs approval when any of these hold. Each one adds a reason to the result:

| Reason | When |
| --- | --- |
| `author-not-docs-member` | The author is not on the docs team. Bot authors count as non-docs authors. |
| `author-membership-unknown` | The team could not be read. Unknown is never treated as "not a member" or as "a member". |
| `full-review` | The change classifies as full review. A `review: light` label overrides this only when a docs team member who is not the PR author applied it. |
| `needs-docs-review-label` | `needs-docs-review` was applied at any point, even if it was removed later. |
| `classification-unavailable` | The classifier failed. |

"Ever applied" and "who applied" come from the `labeled` events in the PR timeline. The rule lives in `approval.py`, as pure functions over plain data: `approval_reasons(author, members, classification, label_events)` returns the reasons, and `light_override(...)` decides whether a light label counts. `classify.py` is unchanged: its advisory labels still treat any human-applied label as an override. The stricter rule applies here only.

The result looks like this: `needs_approval`, `reasons` (`id` and `detail`), `tier`, `author_is_docs_member`, plus the PR, mode and trigger.

## How the classifier runs

The reusable workflow classifies the change with `classify.py` from the pinned docs-actions checkout. It does not read the `review-classification` artifact, because a PR can forge it.

1. A step fetches the PR head and the merge base as git objects into an empty repository, `_pr`. There is no checkout and no work tree. The step holds the workflow token through environment config only, and fails if credentials end up in `_pr/.git/config`. It downloads every blob that the classifier reads.
2. The Classify step runs with no credential. It starts `classify.py` through `env -i` with a short allowlist, so `GH_TOKEN`, the Vault token and the OIDC request variables are all absent, and sets `GIT_NO_LAZY_FETCH=1`. It reads blobs with `git cat-file`. It never executes or imports anything from the PR.

## Docs team membership

The workflow lists the members of the `docs` team of the `elastic` org (child teams count), 100 per page with `--paginate`. Bot logins are never members. If the team cannot be read, membership is `unknown`.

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

`mode` comes from the repository variable `DOCS_APPROVAL_MODE`: `dry-run` or `enforce`. Unset or empty means `dry-run`. In this slice both modes post the same green status, and the job summary shows the mode and the verdict. Later slices use the mode to decide whether a rule can fail the status.

## Inputs

The inputs and their defaults are in the `inputs:` block of [`docs-approval.yml`](../.github/workflows/docs-approval.yml).

## Tests

```bash
cd docs-approval && python3 -m unittest test_approval -v
```
