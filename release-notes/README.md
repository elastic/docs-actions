# Release notes caller workflows

These caller workflows connect a repository to the reusable release notes workflows in `elastic/docs-actions`.

Copy the required files to `.github/workflows/` in the target repository.

| File | Purpose | Required |
| --- | --- | --- |
| [`release-notes.yml`](release-notes.yml) | Validate pull requests and synchronize merged release note data. | Yes |
| [`release-notes-comments.yml`](release-notes-comments.yml) | Explain validation results in pull request comments. | No |
| [`release-notes-changelog-file.yml`](release-notes-changelog-file.yml) | Generate and commit changelog entry files when `require-changelog-file` is enabled. | No |

Download the required caller:

```bash
mkdir -p .github/workflows
curl -sSL https://raw.githubusercontent.com/elastic/docs-actions/v1/release-notes/release-notes.yml \
  -o .github/workflows/release-notes.yml
```

Download the pull request comments caller:

```bash
curl -sSL https://raw.githubusercontent.com/elastic/docs-actions/v1/release-notes/release-notes-comments.yml \
  -o .github/workflows/release-notes-comments.yml
```

Download the changelog file caller only when the repository enables `require-changelog-file`:

```bash
curl -sSL https://raw.githubusercontent.com/elastic/docs-actions/v1/release-notes/release-notes-changelog-file.yml \
  -o .github/workflows/release-notes-changelog-file.yml
```

The release notes and changelog file callers use the default `docs/changelog.yml` configuration path. Add the `config` input to those jobs when the repository uses another path. Refer to the source definitions for the supported inputs:

- [`release-notes.yml`](../.github/workflows/release-notes.yml)
- [`release-notes-comments.yml`](../.github/workflows/release-notes-comments.yml)
- [`release-notes-changelog-file.yml`](../.github/workflows/release-notes-changelog-file.yml)

## Ad-hoc releases

`release-notes.yml` builds and publishes the release notes bundle when a release is published and `bundle-on-release` is set. That covers almost every repository.

A repository that cuts the tag first and publishes the release later (for example, to attach release artifacts) never gets a `release: published` event at the right time. Call [`release-notes-bundle.yml`](../.github/workflows/release-notes-bundle.yml) from its release workflow instead, after the tag exists:

```yaml
jobs:
  release-notes-bundle:
    needs: tag
    permissions:
      contents: read
      id-token: write
      packages: read
      pull-requests: read
    uses: elastic/docs-actions/.github/workflows/release-notes-bundle.yml@v1
    with:
      version: ${{ needs.tag.outputs.tag_name }}
```

Do not combine it with `bundle-on-release` in the same repository, or the bundle is published twice.

## Draft pull requests

Set `skip-drafts` on the `release-notes` job to skip the checks on draft pull requests. A draft then shows the `validate` job as skipped, and it gets no pull request comment. The downloadable caller sets it.

```yaml
on:
  pull_request:
    types: [opened, synchronize, reopened, edited, labeled, unlabeled, ready_for_review, converted_to_draft]

jobs:
  release-notes:
    uses: elastic/docs-actions/.github/workflows/release-notes.yml@v1
    with:
      skip-drafts: true
```

The caller must include `ready_for_review` and `converted_to_draft` in its `pull_request` event types:

- `ready_for_review` runs the checks when a draft is marked ready for review. Without it, nothing checks the pull request until the next push or label change. GitHub counts the skipped check as passing, so the pull request can merge unchecked.
- `converted_to_draft` replaces a failed check with a skipped one when a pull request goes back to draft.

An existing comment stays on a pull request that goes back to draft. The checks update it when the pull request is ready again.

The checks skip a run only when the pull request is still a draft when the run starts. GitHub can start the run for a push to a draft after the pull request is marked ready. Such a run reads the current state from the GitHub API and runs the checks.

Without `skip-drafts`, the checks run on drafts like on any other pull request.

## Require Impact and Action on breaking changes

Set `require-impact-action` on the `release-notes` job to fail pull requests that carry a `breaking-change` type label but whose description lacks an `Impact` or `Action` section. Use a heading (`## Impact`, `## Action`) or a label (`Impact: …`).

```yaml
jobs:
  release-notes:
    uses: elastic/docs-actions/.github/workflows/release-notes.yml@v1
    with:
      require-impact-action: true
```

The pull request comment names the missing sections. When both are present, the comment stays on breaking-change pull requests and shows the captured text, so authors can check it before bundling. The caller already runs on `edited` events, so adding the sections to the description clears the check.

## Comment when the checks pass

By default the pull request comment only appears when a check fails, or to show the captured Impact and Action of a breaking change. Set `comment-on-success` on the `release-notes` job to also comment when the checks pass:

```yaml
jobs:
  release-notes:
    uses: elastic/docs-actions/.github/workflows/release-notes.yml@v1
    with:
      comment-on-success: true
```

The comment says either that the pull request will be part of the release notes, with its type, products and areas, or that it will not be, with the reason (for example the label that excludes it). It is the same comment as the others, so a pull request never gets two: for a breaking change the captured Impact and Action are shown in it too.

## Notes and amends

Two kinds of file change the release notes of a release after the fact. Commit them in a pull request like any other changelog file. The `release-notes` workflow validates them and comments on the pull request, and the push to the default branch uploads them.

| You want to | Create it with | Commit it to |
|---|---|---|
| Add a known issue or an advisory to any version, released or not | `docs-builder changelog note` | `bundle.directory` (default `docs/changelog`), as `note-*.yml` |
| Add, remove or re-intro entries of a version that is already released | `docs-builder changelog bundle-amend` | `bundle.output_directory`, as `{parent}.amend-{N}.yaml` |

If your repository ignores `bundle.output_directory`, add an exception for the amend files, or they cannot be committed.

### Notes

A note applies to the release versions it lists in `products[].versions`. The pull request comment says, for each version, whether a bundle for that release is already published (after upload the scrubber attaches the note to it, unless that bundle is a legacy or hand-authored one) or not yet (the note ships when that release is bundled). A note needs no amend, and the pull request's type label does not apply to it.

### Label the pull request

A pull request that only adds notes or amends must carry a skip label from `rules.create.exclude` in `changelog.yml`, for example `changelog:skip`. The notes and amends do change the release notes, but the pull request itself should not also get an entry of its own, and the skip label is what opts it out of that. Without one, the check fails and lists the labels that would satisfy it. A pull request that has a type label but no skip label passes the `Validate labels` step and fails at `Validate changelog entries, notes and amends`; a pull request with no recognised label at all fails earlier, at `Validate labels`. A pull request that also changes anything else, such as an entry file or code, is not affected.

A skip label does not bypass the validation of the note and amend files. The workflow checks the labels first, so a pull request with no recognised label fails at that step, and its files are validated once the label is fixed.

### Amends

An amend changes a published bundle and is validated before merge:

- the parent bundle must be listed in the published bundle registry, so an unreleased version cannot be amended. To change an unreleased version, add or edit its changelog files;
- the name must be `{parent}.amend-{N}`. The `.amend-notes` sidecar belongs to the scrubber and is rejected;
- every added entry must have a title, a type and a product that the amend declares;
- a published amend cannot change. The check fails when a file with the same name is already published with different content, and names the next free number.

The comment lists each amend with what it does to its parent: entries added, entries removed, and whether it replaces the bundle intro. The comment is posted by the optional `release-notes-comments` caller; without it the check still passes or fails, but nothing is posted on the pull request.

On a push, the workflow uploads amends in a separate step with `no-overwrite: 'true'`. The upload refuses to replace a published amend with different content, so an amend that changed after the check ran fails the job instead of rewriting a release.
