#!/usr/bin/env python3
"""Classify the commits pushed after each approval.

An approval stops counting when the changes between the approved commit and the
PR head would, on their own, need full review. For every approved commit this
runs classify.py over that range and writes a map from the approved commit to
the decision, or to null when the commit is missing (a force-push removed it) or
the range could not be classified. approval.still_counting reads the map.

Only files that the PR itself changes are classified. Merging main into the
branch puts main's files in the range, and they are none of the PR's business.

It needs no token. It reads git objects that an earlier step fetched into
--repo-root and never runs anything from them. That step fetches an approved
commit only when the head descends from it, because the repository is shallow and
a commit that a force-push removed can still exist on GitHub. A commit that is
not in the repository is therefore one that is not in the PR's history.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile

import approval

HERE = os.path.dirname(os.path.abspath(__file__))
CLASSIFY = os.path.join(HERE, "..", "review-classifier", "classify.py")


def parse_name_status(output):
    """Parse `git diff --name-status --no-renames -z`: STATUS NUL path NUL, repeated."""
    parts = output.split("\0")
    return [{"filename": parts[i + 1], "status": parts[i]} for i in range(0, len(parts) - 1, 2) if parts[i]]


def range_files(entries, pr_files):
    """The changed files of the range that the PR itself changes.

    GitHub lists a rename under its new name, and the range shows a deletion under
    the old one, so both names count.
    """
    wanted = {name for f in pr_files for name in (f["filename"], f.get("previous_filename")) if name}
    return [e for e in entries if e["filename"] in wanted]


def approved_commits(reviews, head_sha):
    """Commits with an approval that is still its reviewer's latest opinion, except the head."""
    commits = {r["commit"] for r in approval.latest_opinions(reviews).values() if r["state"] == "APPROVED" and r.get("commit")}
    return sorted(commits - {head_sha})


def git(repo_root, *args):
    return subprocess.run(["git", "-C", repo_root, *args], capture_output=True, check=True, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"}).stdout


def classify_range(repo_root, base, head_sha, pr_files, pr_number, config, work):
    """classify.py's decision for base..head_sha, or None if it cannot be computed."""
    try:
        git(repo_root, "cat-file", "-e", f"{base}^{{commit}}")
        names = git(repo_root, "diff", "--name-status", "--no-renames", "-z", base, head_sha).decode("utf-8", "replace")
        files = os.path.join(work, "range-files.json")
        out = os.path.join(work, "range-classification.json")
        with open(files, "w", encoding="utf-8") as f:
            json.dump(range_files(parse_name_status(names), pr_files), f)
        # No --labels and no --label-events: a human light label must not override the range.
        cmd = [sys.executable, CLASSIFY, "--repo-root", repo_root, "--base-rev", base, "--head-rev", head_sha,
               "--files", files, "--pr-number", str(pr_number), "--head-sha", head_sha, "--dry-run", "--output", out]
        if config:
            cmd += ["--config", config]
        subprocess.run(cmd, capture_output=True, check=True)
        with open(out, encoding="utf-8") as f:
            return json.load(f)
    except (subprocess.CalledProcessError, OSError, ValueError) as e:
        print(f"::warning::Cannot classify the commits after {base}: {e}", file=sys.stderr)
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--repo-root", required=True, help="repository with the PR objects, no work tree")
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--pr-number", type=int, required=True)
    parser.add_argument("--reviews", required=True, help="JSON list of {login, state, commit}")
    parser.add_argument("--files", required=True, help="JSON list of the PR's changed files, from pulls/N/files")
    parser.add_argument("--config", help="classifier config converted to JSON. Defaults apply when missing")
    parser.add_argument("--output", required=True, help="JSON map of approved commit to decision or null")
    args = parser.parse_args(argv)

    with open(args.reviews, encoding="utf-8") as f:
        reviews = json.load(f)
    with open(args.files, encoding="utf-8") as f:
        pr_files = json.load(f)
    config = args.config if args.config and os.path.exists(args.config) else None
    with tempfile.TemporaryDirectory() as work:
        later = {sha: classify_range(args.repo_root, sha, args.head_sha, pr_files, args.pr_number, config, work)
                 for sha in approved_commits(reviews, args.head_sha)}
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(later, f, indent=2)
        f.write("\n")
    print(f"Classified {sum(v is not None for v in later.values())} of {len(later)} approved commit(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
