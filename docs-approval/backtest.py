#!/usr/bin/env python3
"""Replay the docs-approval rules over merged pull requests.

For each PR merged in a window this runs the real rules, imported from
approval.py, later_commits.py and classify.py, on the PR as it stood when it
merged. It writes one row per PR: the verdict, the reasons and the approvals the
PR actually had. A PR that the status would have blocked gets a cause. A PR that
needed no approval but got one is counted as the expected saving.

Team membership is today's, not the membership at merge time.

It needs a local clone of the target repository with its history, and the gh
CLI. A blobless clone works, but it downloads blobs as the classifier reads them.

Example:

    python3 backtest.py --repo elastic/docs-content --repo-root ../docs-content \\
      --config ../docs-content/.github/review-classifier.yml --days 90 \\
      --csv backtest.csv --json backtest.json
"""

import argparse
import csv
import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "review-classifier"))

import approval  # noqa: E402
import classify  # noqa: E402
import later_commits  # noqa: E402

# Why a blocked PR was blocked, beyond the reasons that said it needs an approval.
NO_APPROVAL = "no-approval"
NOT_COUNTING = "approved-but-not-counting"
CANCELLED_LATER = "cancelled-by-later-commits"
CANCELLED_GONE = "cancelled-commit-gone"

BLOB_PATHS = (".md", ".mdx", "redirects.yml", "_redirects")

QUERY = """
query($q: String!, $after: String) {
  search(query: $q, type: ISSUE, first: 25, after: $after) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest {
      number mergedAt headRefOid
      author { login __typename }
      mergeCommit { oid }
      labels(first: 50) { nodes { name } }
      reviews(first: 100) { pageInfo { hasNextPage } nodes { author { login } state commit { oid } } }
      timelineItems(first: 100, itemTypes: [LABELED_EVENT, UNLABELED_EVENT]) {
        pageInfo { hasNextPage }
        nodes { __typename ... on LabeledEvent { actor { login } label { name } } ... on UnlabeledEvent { actor { login } label { name } } }
      }
    } }
  }
}
"""


# -- Pure rules over plain data ------------------------------------------------

def normalize(node):
    """One merged PR from the GraphQL search as the record the rest of this file reads."""
    author = node.get("author") or {}
    events = [
        {"event": "labeled" if e["__typename"] == "LabeledEvent" else "unlabeled",
         "label": (e.get("label") or {}).get("name"), "actor": (e.get("actor") or {}).get("login")}
        for e in node["timelineItems"]["nodes"]
    ]
    reviews = [
        {"login": (r.get("author") or {}).get("login"), "state": r["state"], "commit": (r.get("commit") or {}).get("oid")}
        for r in node["reviews"]["nodes"]
    ]
    return {
        "number": node["number"],
        "author": author.get("login") or "ghost",
        "is_bot": author.get("__typename") == "Bot",
        "merged_at": node["mergedAt"],
        "head_sha": node["headRefOid"],
        "merge_sha": (node.get("mergeCommit") or {}).get("oid"),
        "labels": [l["name"] for l in node["labels"]["nodes"]],
        "label_events": events,
        "reviews": reviews,
        "truncated": node["reviews"]["pageInfo"]["hasNextPage"] or node["timelineItems"]["pageInfo"]["hasNextPage"],
    }


def blocked_cause(decision, actual_approvers):
    """Why a would-fail PR was blocked. A blocked PR always needs an approval, so this is about the approvals."""
    cancelled = decision["cancelled_approvals"]
    if cancelled:
        return CANCELLED_GONE if "gone" in cancelled[0]["reason"] else CANCELLED_LATER
    return NOT_COUNTING if actual_approvers else NO_APPROVAL


def to_row(pr, decision, members, reviews):
    """One report row. actual is every reviewer whose latest opinion is an approval, counted or not."""
    actual = sorted(r["login"] for r in approval.latest_opinions(reviews).values() if r["state"] == "APPROVED")
    blocked = decision["needs_approval"] and decision["verdict"] == approval.WOULD_FAIL
    return {
        "number": pr["number"],
        "author": pr["author"],
        "is_bot": pr["is_bot"],
        "merged_at": pr["merged_at"],
        "tier": decision["tier"],
        "needs_approval": decision["needs_approval"],
        "reasons": [r["id"] for r in decision["reasons"]],
        "verdict": decision["verdict"],
        "counting": [a["login"] for a in decision["approvals"]],
        "actual": actual,
        "cancelled": [f"{c['login']}: {c['reason']}" for c in decision["cancelled_approvals"]],
        "blocked": blocked,
        "cause": blocked_cause(decision, actual) if blocked else "",
        # Needed no approval and still got one from a docs member: the review time that one reviewer saves.
        "saved": not decision["needs_approval"] and bool(approval.counting_approvals(pr["author"], members, reviews)),
        "truncated": pr["truncated"],
        "error": "",
    }


def summarize(rows):
    """Counts for the log. Rows with an error are reported, never dropped."""
    ok = [r for r in rows if not r["error"]]
    blocked = [r for r in ok if r["blocked"]]
    return {
        "rows": len(rows),
        "errors": len(rows) - len(ok),
        "truncated": sum(1 for r in ok if r["truncated"]),
        "needs_approval": sum(1 for r in ok if r["needs_approval"]),
        "needs_none": sum(1 for r in ok if not r["needs_approval"]),
        "would_pass": sum(1 for r in ok if r["needs_approval"] and not r["blocked"]),
        "blocked": len(blocked),
        "blocked_by_cause": dict(Counter(r["cause"] for r in blocked)),
        "blocked_by_reason": dict(Counter(i for r in blocked for i in r["reasons"])),
        "saved": sum(1 for r in ok if r["saved"]),
        "bot_authored": sum(1 for r in ok if r["is_bot"]),
    }


def render_summary(s, repo, since, until, team):
    cause = ", ".join(f"{k} {v}" for k, v in sorted(s["blocked_by_cause"].items())) or "none"
    reason = ", ".join(f"{k} {v}" for k, v in sorted(s["blocked_by_reason"].items())) or "none"
    lines = [
        f"## docs-approval backtest: {repo}, PRs merged {since} to {until}",
        "",
        f"Team membership is today's membership of `{team}`, not the membership at merge time.",
        "",
        f"- Merged PRs: **{s['rows']}** ({s['errors']} could not be replayed, {s['truncated']} had more than 100 reviews or label events)",
        f"- Needed no docs approval: {s['needs_none']}. Of those, {s['saved']} still got an approval from a docs member (the expected saving).",
        f"- Needed an approval: {s['needs_approval']}. Would pass: {s['would_pass']}. Would have been blocked: **{s['blocked']}**.",
        f"- Blocked by cause: {cause}.",
        f"- Blocked PRs by reason (a PR can have several): {reason}.",
        f"- Bot-authored PRs: {s['bot_authored']}.",
    ]
    return "\n".join(lines)


# -- Git and GitHub ------------------------------------------------------------

def run(*cmd, check=True):
    return subprocess.run(cmd, check=check, capture_output=True)


def read_raw_config(path):
    """The caller config as a dict, with yq or PyYAML for YAML. None means the defaults."""
    if not path:
        return None
    if path.endswith((".yml", ".yaml")):
        if shutil.which("yq"):
            return json.loads(run("yq", "-o=json", ".", path).stdout)
        import yaml  # Local fallback when yq is not installed.
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def changed_files(repo_root, base, head):
    """The PR's files, as GitHub would list them, from git so that renames carry both names."""
    out = run("git", "-C", repo_root, "diff", "--name-status", "-M", "-z", base, head).stdout.decode("utf-8", "replace").split("\0")
    files, i = [], 0
    while i < len(out) and out[i]:
        status = out[i]
        if status[0] in "RC":
            files.append({"status": status, "previous_filename": out[i + 1], "filename": out[i + 2]})
            i += 3
        else:
            files.append({"status": status, "filename": out[i + 1]})
            i += 2
    return files


def prefetch_blobs(repo_root, base, head, files):
    """Download the blobs of the changed pages in one batch. A blobless clone would fetch them one by one otherwise."""
    paths = sorted({n for f in files for n in (f["filename"], f.get("previous_filename")) if n and n.endswith(BLOB_PATHS)})
    for i in range(0, len(paths), 200):
        run("git", "-C", repo_root, "--literal-pathspecs", "diff", "--no-renames", "--stat", base, head, "--", *paths[i:i + 200], check=False)


def is_ancestor(repo_root, sha, head):
    """True when head descends from sha. A missing commit is not an ancestor, as in the workflow."""
    return run("git", "-C", repo_root, "merge-base", "--is-ancestor", sha, head, check=False).returncode == 0


def fetch_commits(repo_root, shas):
    """Fetch commits from origin in batches. One missing commit fails a batch, so retry it one by one."""
    shas = sorted(set(shas))
    for i in range(0, len(shas), 40):
        batch = shas[i:i + 40]
        if run("git", "-C", repo_root, "fetch", "--no-tags", "-q", "origin", *batch, check=False).returncode != 0:
            for sha in batch:
                run("git", "-C", repo_root, "fetch", "--no-tags", "-q", "origin", sha, check=False)


def process_pr(pr, repo_root, members, config, raw_config_path, reader, team):
    """Replay the rules on one merged PR. The head and the approved commits must be in the clone."""
    head = pr["head_sha"]
    base = run("git", "-C", repo_root, "merge-base", head, f"{pr['merge_sha']}^1").stdout.decode().strip()
    files = changed_files(repo_root, base, head)
    prefetch_blobs(repo_root, base, head, files)
    classification = classify.classify(
        files,
        read_base=lambda p: reader.read(base, p),
        read_head=lambda p: reader.read(head, p),
        list_head_files=lambda: reader.list_files(head),
        config=config, labels=pr["labels"], label_events=pr["label_events"],
    )
    reviews = pr["reviews"]
    later = {}
    with tempfile.TemporaryDirectory() as work:
        for sha in later_commits.approved_commits(reviews, head):
            later[sha] = None
            if is_ancestor(repo_root, sha, head):
                prefetch_blobs(repo_root, sha, head, files)
                later[sha] = later_commits.classify_range(repo_root, sha, head, files, pr["number"], raw_config_path, work)
    decision = approval.evaluate(
        {"number": pr["number"], "head_sha": head, "author": pr["author"]},
        members, classification, pr["label_events"], "dry-run", "backtest", team, reviews, later)
    return to_row(pr, decision, members, reviews)


def graphql(query, **variables):
    cmd = ["gh", "api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        if v is not None:
            cmd += ["-f", f"{k}={v}"]
    return json.loads(run(*cmd).stdout)["data"]


def merged_prs(repo, since, until, limit):
    """Every PR merged in the window, as records, plus the count GitHub reports."""
    q = f"repo:{repo} is:pr is:merged merged:{since}..{until}"
    prs, after, total = [], None, 0
    while True:
        page = graphql(QUERY, q=q, after=after)["search"]
        total = page["issueCount"]
        prs += [normalize(n) for n in page["nodes"] if n]
        if not page["pageInfo"]["hasNextPage"] or (limit and len(prs) >= limit):
            break
        after = page["pageInfo"]["endCursor"]
    return (prs[:limit] if limit else prs), total


def docs_members(org, team):
    out = run("gh", "api", "--paginate", f"orgs/{org}/teams/{team}/members?per_page=100", "--jq", ".[].login").stdout.decode()
    return frozenset(line.strip().lower() for line in out.splitlines() if line.strip())


CSV_FIELDS = ["number", "author", "merged_at", "tier", "needs_approval", "reasons", "verdict", "counting", "actual",
              "cancelled", "blocked", "cause", "saved", "truncated", "is_bot", "error"]


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ";".join(v) if isinstance(v, list) else v for k, v in r.items()})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--repo", required=True, help="owner/name on GitHub")
    parser.add_argument("--repo-root", required=True, help="local clone with history")
    parser.add_argument("--config", help="the repo's .github/review-classifier.yml, or JSON")
    parser.add_argument("--docs-team", default="docs")
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--limit", type=int, help="replay only the first N PRs, for a trial run")
    parser.add_argument("--csv")
    parser.add_argument("--json")
    args = parser.parse_args(argv)

    until = datetime.date.today()
    since = until - datetime.timedelta(days=args.days)
    raw = read_raw_config(args.config)
    config = classify.load_config(raw)
    org = args.repo.split("/")[0]
    members = docs_members(org, args.docs_team)
    prs, total = merged_prs(args.repo, since.isoformat(), until.isoformat(), args.limit)
    print(f"{len(prs)} of {total} merged PRs from the search; {len(members)} docs team members", file=sys.stderr)

    fetch_commits(args.repo_root, [p["head_sha"] for p in prs] + [s for p in prs for s in later_commits.approved_commits(p["reviews"], p["head_sha"])])
    reader = classify.GitReader(args.repo_root)
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        raw_path = None
        if raw is not None:
            raw_path = os.path.join(tmp, "config.json")
            with open(raw_path, "w", encoding="utf-8") as f:
                json.dump(raw, f)
        try:
            for i, pr in enumerate(prs, 1):
                try:
                    rows.append(process_pr(pr, args.repo_root, members, config, raw_path, reader, args.docs_team))
                except Exception as e:  # One bad PR must not hide the rest. It stays in the report as an error row.
                    rows.append({"number": pr["number"], "author": pr["author"], "is_bot": pr["is_bot"], "merged_at": pr["merged_at"],
                                 "error": f"{type(e).__name__}: {e}"[:200], "blocked": False})
                if i % 25 == 0:
                    print(f"  replayed {i}/{len(prs)}", file=sys.stderr)
        finally:
            reader.close()

    summary = summarize(rows)
    if args.csv:
        write_csv(args.csv, rows)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"summary": summary, "search_total": total, "rows": rows}, f, indent=2)
    print(render_summary(summary, args.repo, since, until, args.docs_team))
    if not args.limit and len(rows) != total:
        print(f"::warning::{len(rows)} rows but GitHub reports {total} merged PRs", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
