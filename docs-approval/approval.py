#!/usr/bin/env python3
"""Evaluate the docs-approval status for one pull request.

This slice has no approval rules. The state is always "success" and the status
is informational. The script records whether the PR author is a docs team
member so later slices can build rules on the same decision record.

It reads only data that the workflow collected through the GitHub API. It never
reads files from the pull request.
"""

import argparse
import json
import sys

SCHEMA = 1
CONTEXT = "docs-approval"
MODES = ("dry-run", "enforce")
MEMBERSHIP = ("true", "false", "unknown")
DESCRIPTION_MAX = 140


def parse_mode(value):
    """Unset or empty means dry-run. Any other unknown value is an error."""
    mode = (value or "").strip() or "dry-run"
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, got {mode!r}")
    return mode


def parse_membership(value):
    """Map the workflow's membership output to True, False, or None (unknown)."""
    if value not in MEMBERSHIP:
        raise ValueError(f"membership must be one of {', '.join(MEMBERSHIP)}, got {value!r}")
    return {"true": True, "false": False, "unknown": None}[value]


def describe(is_member, mode):
    if is_member is True:
        who = "Author is a docs team member"
    elif is_member is False:
        who = "Author is not a docs team member"
    else:
        who = "Docs team membership unknown"
    suffix = " (dry-run)" if mode == "dry-run" else ""
    return f"{who}. No approval rules yet{suffix}."[:DESCRIPTION_MAX]


def evaluate(pr, is_member, mode, trigger, docs_team):
    """Build the decision record. The state is always success."""
    return {
        "schema": SCHEMA,
        "pr_number": int(pr["number"]),
        "head_sha": pr["head_sha"],
        "author": pr["author"],
        "docs_team": docs_team,
        "author_is_docs_member": is_member,
        "mode": mode,
        "trigger": trigger,
        "state": "success",
        "description": describe(is_member, mode),
    }


def render_summary(decision):
    member = {True: "yes", False: "no", None: "unknown"}[decision["author_is_docs_member"]]
    lines = [
        f"## docs-approval for PR #{decision['pr_number']}",
        "",
        f"- Status: `{decision['state']}` (informational, no approval rules yet)",
        f"- Mode: `{decision['mode']}`",
        f"- Head SHA: `{decision['head_sha']}`",
        f"- Author: `{decision['author']}`",
        f"- Author is a member of `{decision['docs_team']}`: {member}",
        f"- Trigger: `{decision['trigger']}`",
        "",
    ]
    if decision["mode"] == "dry-run":
        lines.append("Dry run: the status above is the one that gets posted. Set `DOCS_APPROVAL_MODE` to `enforce` to change the mode.")
        lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", required=True, help="JSON file with number, head_sha, author")
    parser.add_argument("--membership", required=True, help="true, false or unknown")
    parser.add_argument("--mode", default="", help="dry-run or enforce. Empty means dry-run")
    parser.add_argument("--trigger", required=True, help="the event that started the run")
    parser.add_argument("--docs-team", required=True)
    parser.add_argument("--output", required=True, help="decision.json path")
    parser.add_argument("--summary", required=True, help="summary markdown path")
    args = parser.parse_args(argv)

    with open(args.pr, encoding="utf-8") as f:
        pr = json.load(f)
    for key in ("number", "head_sha", "author"):
        if not pr.get(key):
            print(f"::error::pr.json is missing {key}", file=sys.stderr)
            return 1

    try:
        mode = parse_mode(args.mode)
        is_member = parse_membership(args.membership)
    except ValueError as e:
        print(f"::error::{e}", file=sys.stderr)
        return 1

    decision = evaluate(pr, is_member, mode, args.trigger, args.docs_team)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(decision, f, indent=2)
        f.write("\n")
    with open(args.summary, "w", encoding="utf-8") as f:
        f.write(render_summary(decision))
    print(decision["description"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
