#!/usr/bin/env python3
"""Evaluate the docs-approval status for one pull request.

The rule says whether the PR needs a docs approval and why. The state is still
always "success" and the status is informational. This slice does not count
approvals.

The rule is a set of pure functions over plain data (see approval_reasons). It
reads only data that the workflow collected through the GitHub API, and the
classifier output that the workflow computed from main code over the PR head
git objects. It never reads files from the pull request and never reads the
review-classification artifact.
"""

import argparse
import json
import sys

SCHEMA = 2
MODES = ("dry-run", "enforce")
DESCRIPTION_MAX = 140
NEEDS_REVIEW_LABEL = "needs-docs-review"

# Reason ids. Later slices add their own ids and leave these alone.
AUTHOR_NOT_MEMBER = "author-not-docs-member"
AUTHOR_UNKNOWN = "author-membership-unknown"
FULL_REVIEW = "full-review"
LABEL_APPLIED = "needs-docs-review-label"
NO_CLASSIFICATION = "classification-unavailable"


def parse_mode(value):
    """Unset or empty means dry-run. Any other unknown value is an error."""
    mode = (value or "").strip() or "dry-run"
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, got {mode!r}")
    return mode


def is_docs_member(login, members):
    """True or False, or None when the team is unknown.

    members is a collection of lowercase logins, or None when it could not be
    read. Bot logins are never members, even when the team is unknown.
    """
    if not login or login.endswith("[bot]"):
        return False
    if members is None:
        return None
    return login.lower() in members


def light_override(author, members, classification, label_events):
    """Describe a light label that lowered a full review, or None if there is none.

    classify.py lets any human-applied light label win. Here it counts only when
    the actor of the latest `labeled` event is a docs member other than the PR
    author. The result is {label, actor, counts}.
    """
    if not classification or classification.get("tier") != "light" or classification.get("computed_tier") != "full":
        return None
    label = classification.get("override")
    actor = None
    for event in label_events:
        if event.get("event") == "labeled" and event.get("label") == label:
            actor = event.get("actor")
    counts = (
        actor is not None
        and actor.lower() != (author or "").lower()
        and is_docs_member(actor, members) is True
    )
    return {"label": label, "actor": actor, "counts": counts}


def _reason(reason_id, detail):
    return {"id": reason_id, "detail": detail}


def approval_reasons(author, members, classification, label_events):
    """Why the PR needs a docs approval. An empty list means it does not.

    Inputs are plain data:
    - author: PR author login.
    - members: lowercase docs team logins, or None when unknown.
    - classification: classify.py fields {tier, computed_tier, override,
      reasons}, or None when classification failed.
    - label_events: [{event, label, actor}] from the PR timeline.
    """
    reasons = []

    member = is_docs_member(author, members)
    if member is False:
        reasons.append(_reason(AUTHOR_NOT_MEMBER, f"{author} is not a docs team member"))
    elif member is None:
        reasons.append(_reason(AUTHOR_UNKNOWN, "docs team membership could not be read"))

    if classification is None:
        reasons.append(_reason(NO_CLASSIFICATION, "the change could not be classified"))
    elif classification.get("tier") == "full":
        reasons.append(_reason(FULL_REVIEW, _full_detail(classification)))
    else:
        override = light_override(author, members, classification, label_events)
        if override and not override["counts"]:
            reasons.append(_reason(FULL_REVIEW, (
                f"the change classifies as full review and the `{override['label']}` label "
                f"was applied by {override['actor']}, who is not a docs team member other than the author"
            )))

    # Ever applied: removing the label later does not clear it.
    if any(e.get("event") == "labeled" and e.get("label") == NEEDS_REVIEW_LABEL for e in label_events):
        reasons.append(_reason(LABEL_APPLIED, f"`{NEEDS_REVIEW_LABEL}` was applied at some point"))

    return reasons


def _full_detail(classification):
    if classification.get("computed_tier") != "full":
        return f"the `{classification['override']}` label set full review"
    triggers = sorted({r["id"] for r in classification.get("reasons", [])})
    return "the change classifies as full review" + (f": {', '.join(triggers)}" if triggers else "")


def describe(reasons, mode):
    suffix = " (dry-run)" if mode == "dry-run" else ""
    if not reasons:
        text = "No docs approval needed"
    else:
        text = "Docs approval needed: " + ", ".join(r["id"] for r in reasons)
    return (text + suffix)[:DESCRIPTION_MAX]


def evaluate(pr, members, classification, label_events, mode, trigger, docs_team):
    """Build the decision record. The state is always success."""
    reasons = approval_reasons(pr["author"], members, classification, label_events)
    return {
        "schema": SCHEMA,
        "pr_number": pr["number"],
        "head_sha": pr["head_sha"],
        "author": pr["author"],
        "docs_team": docs_team,
        "author_is_docs_member": is_docs_member(pr["author"], members),
        "tier": classification.get("tier") if classification else None,
        "needs_approval": bool(reasons),
        "reasons": reasons,
        "mode": mode,
        "trigger": trigger,
        "state": "success",
        "description": describe(reasons, mode),
    }


def render_summary(decision):
    member = {True: "yes", False: "no", None: "unknown"}[decision["author_is_docs_member"]]
    verdict = "needed" if decision["needs_approval"] else "not needed"
    lines = [
        f"## docs-approval for PR #{decision['pr_number']}",
        "",
        f"- Docs approval: **{verdict}**",
        f"- Status: `{decision['state']}` (informational, approvals are not counted yet)",
        f"- Mode: `{decision['mode']}`",
        f"- Head SHA: `{decision['head_sha']}`",
        f"- Author: `{decision['author']}`",
        f"- Author is a member of `{decision['docs_team']}`: {member}",
        f"- Review tier: `{decision['tier'] or 'unknown'}`",
        f"- Trigger: `{decision['trigger']}`",
        "",
    ]
    if decision["reasons"]:
        lines.append("Reasons:")
        lines.extend(f"- `{r['id']}`: {r['detail']}" for r in decision["reasons"])
        lines.append("")
    if decision["mode"] == "dry-run":
        lines.append("Dry run: the status above is the one that gets posted. Set `DOCS_APPROVAL_MODE` to `enforce` to change the mode.")
        lines.append("")
    return "\n".join(lines)


def _load(path, default):
    """Read JSON from path. A missing or empty path gives the default."""
    if not path:
        return default
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read().strip()
    except FileNotFoundError:
        return default
    return json.loads(text) if text else default


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", required=True, help="JSON file with number, head_sha, author")
    parser.add_argument("--members", help="JSON list of docs team logins. Missing, empty or null means unknown")
    parser.add_argument("--classification", help="classify.py decision JSON. Missing means unavailable")
    parser.add_argument("--label-events", help="JSON list of {event, label, actor}")
    parser.add_argument("--mode", default="", help="dry-run or enforce. Empty means dry-run")
    parser.add_argument("--trigger", required=True, help="the event that started the run")
    parser.add_argument("--docs-team", required=True)
    parser.add_argument("--output", required=True, help="docs-approval-result.json path")
    parser.add_argument("--summary", required=True, help="summary markdown path")
    args = parser.parse_args(argv)

    try:
        mode = parse_mode(args.mode)
        pr = _load(args.pr, None)
        members = _load(args.members, None)
        classification = _load(args.classification, None)
        label_events = _load(args.label_events, [])
    except (ValueError, OSError) as e:
        print(f"::error::{e}", file=sys.stderr)
        return 1
    if members is not None:
        members = frozenset(m.lower() for m in members)

    decision = evaluate(pr, members, classification, label_events, mode, args.trigger, args.docs_team)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(decision, f, indent=2)
        f.write("\n")
    with open(args.summary, "w", encoding="utf-8") as f:
        f.write(render_summary(decision))
    print(decision["description"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
