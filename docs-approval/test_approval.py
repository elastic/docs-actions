import json
import os
import re
import tempfile
import unittest

import approval

HERE = os.path.dirname(os.path.abspath(__file__))

PR = {"number": 42, "head_sha": "a" * 40, "author": "octocat"}


class ParseModeTest(unittest.TestCase):
    def test_unset_means_dry_run(self):
        self.assertEqual(approval.parse_mode(""), "dry-run")
        self.assertEqual(approval.parse_mode(None), "dry-run")
        self.assertEqual(approval.parse_mode("  "), "dry-run")

    def test_known_modes(self):
        self.assertEqual(approval.parse_mode("dry-run"), "dry-run")
        self.assertEqual(approval.parse_mode("enforce"), "enforce")

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            approval.parse_mode("on")


def case(name):
    with open(os.path.join(HERE, "testdata", name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def ids(reasons):
    return [r["id"] for r in reasons]


class IsDocsMemberTest(unittest.TestCase):
    def test_case_insensitive_member(self):
        self.assertIs(approval.is_docs_member("Writer1", frozenset({"writer1"})), True)

    def test_non_member(self):
        self.assertIs(approval.is_docs_member("outsider", frozenset({"writer1"})), False)

    def test_unknown_team(self):
        self.assertIsNone(approval.is_docs_member("writer1", None))

    def test_bot_is_never_a_member(self):
        self.assertIs(approval.is_docs_member("dependabot[bot]", frozenset({"dependabot[bot]"})), False)
        self.assertIs(approval.is_docs_member("dependabot[bot]", None), False)


class RulesAloneTest(unittest.TestCase):
    """Each fixture trips one rule, or none. The fixtures are in testdata/."""

    def reasons(self, name):
        c = case(name)
        return approval.approval_reasons(
            c["author"], frozenset(c["members"]), c["classification"], c["label_events"])

    def test_every_fixture(self):
        names = ["writer-light", "non-docs-author", "full-review", "label-removed",
                 "light-by-other-member", "light-self-applied", "light-by-non-member"]
        for name in names:
            with self.subTest(name):
                c = case(name)
                self.assertEqual(ids(self.reasons(name)), c["ids"])
                self.assertEqual(bool(self.reasons(name)), c["needs_approval"])

    def test_writer_light_needs_no_approval(self):
        self.assertEqual(self.reasons("writer-light"), [])

    def test_non_docs_author_alone(self):
        self.assertEqual(ids(self.reasons("non-docs-author")), [approval.AUTHOR_NOT_MEMBER])

    def test_full_review_alone(self):
        self.assertEqual(ids(self.reasons("full-review")), [approval.FULL_REVIEW])

    def test_label_applied_then_removed_still_needs_approval(self):
        self.assertEqual(ids(self.reasons("label-removed")), [approval.LABEL_APPLIED])

    def test_unlabeled_alone_does_not_count_as_applied(self):
        events = [{"event": "unlabeled", "label": "needs-docs-review", "actor": "reviewer1"}]
        self.assertEqual(approval.approval_reasons("writer1", frozenset({"writer1"}), LIGHT, events), [])

    def test_light_label_from_other_member_overrides_full(self):
        self.assertEqual(self.reasons("light-by-other-member"), [])

    def test_self_applied_light_label_does_not_override_full(self):
        self.assertEqual(ids(self.reasons("light-self-applied")), [approval.FULL_REVIEW])

    def test_self_applied_light_label_is_compared_ignoring_case(self):
        c = case("light-self-applied")
        events = [dict(e, actor="WRITER1") for e in c["label_events"]]
        got = approval.approval_reasons("writer1", frozenset(c["members"]), c["classification"], events)
        self.assertEqual(ids(got), [approval.FULL_REVIEW])

    def test_light_label_from_non_member_does_not_override_full(self):
        self.assertEqual(ids(self.reasons("light-by-non-member")), [approval.FULL_REVIEW])

    def test_latest_labeled_event_decides_who_applied_the_light_label(self):
        # A member applied it, it was removed, and the author applied it again.
        c = case("light-by-other-member")
        events = c["label_events"] + [
            {"event": "unlabeled", "label": "review: light", "actor": "reviewer1"},
            {"event": "labeled", "label": "review: light", "actor": "writer1"},
        ]
        got = approval.approval_reasons("writer1", frozenset(c["members"]), c["classification"], events)
        self.assertEqual(ids(got), [approval.FULL_REVIEW])

    def test_bot_author_needs_approval(self):
        got = approval.approval_reasons("dependabot[bot]", frozenset({"writer1"}), LIGHT, [])
        self.assertEqual(ids(got), [approval.AUTHOR_NOT_MEMBER])

    def test_unknown_membership_needs_approval_and_says_unknown(self):
        got = approval.approval_reasons("writer1", None, LIGHT, [])
        self.assertEqual(ids(got), [approval.AUTHOR_UNKNOWN])

    def test_unknown_membership_never_lets_a_light_label_override(self):
        c = case("light-by-other-member")
        got = approval.approval_reasons("writer1", None, c["classification"], c["label_events"])
        self.assertEqual(ids(got), [approval.AUTHOR_UNKNOWN, approval.FULL_REVIEW])

    def test_missing_classification_needs_approval(self):
        got = approval.approval_reasons("writer1", frozenset({"writer1"}), None, [])
        self.assertEqual(ids(got), [approval.NO_CLASSIFICATION])

    def test_skip_tier_needs_no_approval(self):
        skip = {"tier": "skip", "computed_tier": "skip", "override": None, "reasons": []}
        self.assertEqual(approval.approval_reasons("writer1", frozenset({"writer1"}), skip, []), [])

    def test_reasons_add_up(self):
        c = case("full-review")
        events = case("label-removed")["label_events"]
        got = approval.approval_reasons("outsider", frozenset(c["members"]), c["classification"], events)
        self.assertEqual(ids(got), [approval.AUTHOR_NOT_MEMBER, approval.FULL_REVIEW, approval.LABEL_APPLIED])


LIGHT = {"tier": "light", "computed_tier": "light", "override": None, "reasons": []}


class EvaluateTest(unittest.TestCase):
    def test_state_is_always_success(self):
        for name in ("writer-light", "non-docs-author", "full-review", "label-removed", "light-self-applied"):
            c = case(name)
            for mode in approval.MODES:
                d = approval.evaluate(dict(PR, author=c["author"]), frozenset(c["members"]), c["classification"], c["label_events"], mode, "x", "docs")
                self.assertEqual(d["state"], "success")
                self.assertEqual(d["needs_approval"], c["needs_approval"])

    def test_records_inputs_and_verdict(self):
        c = case("full-review")
        d = approval.evaluate(PR, frozenset({"octocat"}), c["classification"], [], "dry-run", "workflow_run", "docs")
        self.assertEqual(d["pr_number"], 42)
        self.assertEqual(d["head_sha"], "a" * 40)
        self.assertIs(d["author_is_docs_member"], True)
        self.assertEqual(d["tier"], "full")
        self.assertTrue(d["needs_approval"])
        self.assertEqual(ids(d["reasons"]), [approval.FULL_REVIEW])
        self.assertEqual(d["trigger"], "workflow_run")
        self.assertEqual(d["schema"], 4)

    def test_description_fits_the_status_limit(self):
        reasons = [{"id": "x" * 60, "detail": ""}] * 4
        verdict = approval.approval_verdict(reasons, [])
        self.assertLessEqual(len(approval.describe(reasons, verdict, "dry-run")), 140)
        approvals = [{"login": "r" * 60, "commit": "c"}] * 4
        verdict = approval.approval_verdict(reasons, approvals)
        self.assertLessEqual(len(approval.describe(reasons, verdict, "dry-run")), 140)

    def test_description_names_the_verdict(self):
        reason = [{"id": "full-review", "detail": ""}]
        none, pass_, fail = (approval.approval_verdict([], []),
                             approval.approval_verdict(reason, [{"login": "reviewer1", "commit": "c"}]),
                             approval.approval_verdict(reason, []))
        self.assertIn("No docs approval needed", approval.describe([], none, "enforce"))
        self.assertIn("Would pass: approved by reviewer1", approval.describe(reason, pass_, "enforce"))
        self.assertIn("Would fail", approval.describe(reason, fail, "enforce"))
        self.assertIn("full-review", approval.describe(reason, fail, "enforce"))
        self.assertIn("(dry-run)", approval.describe([], none, "dry-run"))
        self.assertNotIn("dry-run", approval.describe([], none, "enforce"))

    def test_verdict_for_each_case_is_recorded(self):
        c = case("full-review")
        members = frozenset(c["members"] + ["octocat"])
        def verdict(author, reviews):
            d = approval.evaluate(dict(PR, author=author), members, c["classification"], [], "dry-run", "x", "docs", reviews)
            return d["verdict"], d["verdict_reason"], d["state"]
        self.assertEqual(verdict("octocat", [])[0], approval.WOULD_FAIL)
        self.assertEqual(verdict("octocat", [{"login": "reviewer1", "state": "APPROVED", "commit": PR["head_sha"]}])[:2],
                         (approval.WOULD_PASS, "approved by reviewer1"))
        reason = verdict("octocat", None)
        self.assertEqual(reason[0], approval.WOULD_FAIL)
        self.assertIn("could not be read", reason[1])
        # The status stays green in every case.
        self.assertEqual({verdict("octocat", r)[2] for r in ([], None)}, {"success"})

    def test_nothing_needed_passes_without_an_approval(self):
        d = approval.evaluate(PR, frozenset({"octocat"}), LIGHT, [], "dry-run", "x", "docs", [])
        self.assertEqual(d["verdict"], approval.WOULD_PASS)
        self.assertEqual(d["approvals"], [])


class CountingApprovalsTest(unittest.TestCase):
    """Fixtures are in testdata/reviews-*.json."""

    def counts(self, name):
        c = case(name)
        got = approval.counting_approvals(c["author"], frozenset(c["members"]), c["reviews"])
        return [a["login"] for a in got], c["counts"]

    def test_every_fixture(self):
        names = sorted(n[:-5] for n in os.listdir(os.path.join(HERE, "testdata")) if n.startswith("reviews-"))
        self.assertGreaterEqual(len(names), 8)
        for name in names:
            with self.subTest(name):
                got, want = self.counts(name)
                self.assertEqual(got, want)

    def test_member_approval_counts_with_its_commit(self):
        c = case("reviews-approved-by-member")
        got = approval.counting_approvals(c["author"], frozenset(c["members"]), c["reviews"])
        self.assertEqual(got, [{"login": "reviewer1", "commit": "c1"}])

    def test_author_approval_does_not_count_ignoring_case(self):
        reviews = [{"login": "Writer1", "state": "APPROVED", "commit": "c"}]
        self.assertEqual(approval.counting_approvals("writer1", frozenset({"writer1"}), reviews), [])

    def test_unknown_membership_never_counts(self):
        reviews = [{"login": "reviewer1", "state": "APPROVED", "commit": "c"}]
        self.assertEqual(approval.counting_approvals("writer1", None, reviews), [])

    def test_bot_approval_does_not_count(self):
        reviews = [{"login": "github-actions[bot]", "state": "APPROVED", "commit": "c"}]
        self.assertEqual(approval.counting_approvals("writer1", frozenset({"github-actions[bot]"}), reviews), [])

    def test_pending_and_ghost_reviews_are_ignored(self):
        reviews = [{"login": None, "state": "APPROVED"}, {"login": "reviewer1", "state": "PENDING"}]
        self.assertEqual(approval.counting_approvals("writer1", frozenset({"reviewer1"}), reviews), [])

    def test_no_reviews_means_no_approvals(self):
        self.assertEqual(approval.counting_approvals("writer1", frozenset({"reviewer1"}), []), [])


class CliTest(unittest.TestCase):
    def run_cli(self, pr, members, classification, label_events, mode="", reviews=None):
        with tempfile.TemporaryDirectory() as d:
            def dump(name, value):
                path = os.path.join(d, name)
                if value is not None:  # None leaves the file missing
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(value, f)
                return path
            out = os.path.join(d, "docs-approval-result.json")
            summary = os.path.join(d, "summary.md")
            code = approval.main([
                "--pr", dump("pr.json", pr), "--members", dump("members.json", members),
                "--classification", dump("classification.json", classification),
                "--label-events", dump("label-events.json", label_events),
                "--reviews", dump("reviews.json", reviews),
                "--mode", mode, "--trigger", "workflow_dispatch", "--docs-team", "docs",
                "--output", out, "--summary", summary,
            ])
            decision = summary_text = None
            if code == 0:
                with open(out, encoding="utf-8") as f:
                    decision = json.load(f)
                with open(summary, encoding="utf-8") as f:
                    summary_text = f.read()
            return code, decision, summary_text

    def test_writes_result_and_summary_with_reasons(self):
        c = case("full-review")
        code, decision, summary = self.run_cli(PR, c["members"], c["classification"], [])
        self.assertEqual(code, 0)
        self.assertEqual(decision["mode"], "dry-run")
        self.assertEqual(decision["state"], "success")
        self.assertTrue(decision["needs_approval"])
        self.assertIn("PR #42", summary)
        self.assertIn("**needed**", summary)
        self.assertIn("`full-review`", summary)
        self.assertIn("Dry run", summary)

    def test_summary_for_a_pr_that_needs_nothing(self):
        code, _, summary = self.run_cli(PR, ["octocat"], LIGHT, [], "enforce")
        self.assertEqual(code, 0)
        self.assertIn("**not needed**", summary)
        self.assertNotIn("Dry run", summary)

    def test_missing_files_mean_unknown_and_unavailable(self):
        code, decision, _ = self.run_cli(PR, None, None, [])
        self.assertEqual(code, 0)
        self.assertIsNone(decision["author_is_docs_member"])
        self.assertEqual(ids(decision["reasons"]), [approval.AUTHOR_UNKNOWN, approval.NO_CLASSIFICATION])

    def test_member_beyond_the_first_page_is_found(self):
        # The workflow lists members with --paginate and per_page=100. A team over
        # 100 people spans several pages, and the last page must still count.
        members = [f"member{i}" for i in range(250)] + ["octocat"]
        code, decision, _ = self.run_cli(PR, members, LIGHT, [])
        self.assertEqual(code, 0)
        self.assertIs(decision["author_is_docs_member"], True)
        self.assertEqual(decision["reasons"], [])

    def test_summary_lists_the_approvals_that_count(self):
        head = PR["head_sha"]
        reviews = [{"login": "reviewer1", "state": "APPROVED", "commit": head}]
        code, decision, summary = self.run_cli(PR, ["octocat", "reviewer1"], case("full-review")["classification"], [], "", reviews)
        self.assertEqual(code, 0)
        self.assertEqual(decision["verdict"], approval.WOULD_PASS)
        self.assertEqual(decision["approvals"], [{"login": "reviewer1", "commit": head}])
        self.assertIn("**would pass**, approved by reviewer1", summary)
        self.assertIn(f"`reviewer1` at `{head}`", summary)

    def test_missing_reviews_fail_closed(self):
        code, decision, summary = self.run_cli(PR, ["octocat"], case("full-review")["classification"], [])
        self.assertEqual(code, 0)
        self.assertEqual(decision["verdict"], approval.WOULD_FAIL)
        self.assertIn("**would fail**", summary)

    def test_bad_mode_fails(self):
        code, _, _ = self.run_cli(PR, ["octocat"], LIGHT, [], "bogus")
        self.assertEqual(code, 1)


def workflow_steps():
    """Split the reusable workflow into step blocks by their `- name:` lines."""
    path = os.path.join(HERE, "..", ".github", "workflows", "docs-approval.yml")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return {m.group(1): m.group(0) for m in re.finditer(r"^      - name: (.+?)\n(?:(?!^      - name: ).*\n?)*", text, re.M)}


class WorkflowTest(unittest.TestCase):
    def test_steps_are_found(self):
        self.assertIn("Classify", workflow_steps())
        self.assertIn("List docs team members", workflow_steps())

    def test_members_are_listed_with_pagination(self):
        step = workflow_steps()["List docs team members"]
        self.assertIn("gh api --paginate", step)
        self.assertIn("members?per_page=100", step)

    def test_reviews_are_listed_in_order_with_pagination(self):
        step = workflow_steps()["Collect pull request data"]
        self.assertIn('gh api --paginate "repos/$GH_REPO/pulls/$PR_NUMBER/reviews?per_page=100"', step)
        self.assertIn("commit: .commit_id", step)
        self.assertIn('--reviews "$WORK/reviews.json"', workflow_steps()["Evaluate"])

    def test_steps_with_a_pipe_use_bash_for_pipefail(self):
        for name, step in workflow_steps().items():
            run = step.split("        run: |", 1)[1] if "        run: |" in step else ""
            code = "\n".join(line for line in run.splitlines() if not line.lstrip().startswith("#"))
            if re.search(r"(?<!\|)\|(?!\|)", code):
                with self.subTest(name):
                    self.assertIn("shell: bash", step)

    def test_classify_steps_hold_no_token(self):
        for name in ("Classify", "Classify later commits"):
            step = workflow_steps()[name]
            with self.subTest(name):
                for needle in ("GH_TOKEN", "GITHUB_TOKEN", "github.token", "steps.token", "secrets."):
                    self.assertNotIn(needle, step)
                self.assertIn("env -i", step)
                self.assertIn("ACTIONS_ID_TOKEN_REQUEST_TOKEN", step)
                self.assertIn("ACTIONS_ID_TOKEN_REQUEST_URL", step)
                self.assertIn("GIT_NO_LAZY_FETCH=1", step)

    def test_later_commits_are_classified_without_labels(self):
        step = workflow_steps()["Classify later commits"]
        self.assertNotIn("--labels", step)
        self.assertNotIn("--label-events", step)
        self.assertIn("later_commits.py", step)
        self.assertIn('--later "$WORK/later.json"', workflow_steps()["Evaluate"])

    def test_only_approved_commits_in_the_history_are_fetched(self):
        # A force-pushed commit can stay fetchable, so ancestry decides, not existence.
        step = workflow_steps()["Fetch pull request objects"]
        self.assertIn("approved-commits.txt", step)
        # One rule picks the commits, in Python. A copy in jq would drift from it.
        self.assertIn("later_commits.approved_commits", step)
        self.assertNotIn('select(.state == "APPROVED")', step)
        self.assertIn('compare/$sha...$HEAD_SHA" --jq .status', step)
        self.assertLess(step.index("compare/$sha...$HEAD_SHA"), step.index('fetch --no-tags --depth=1 --filter=blob:none origin "$sha"'))
        # Only a 404 means the commit is gone. Any other failure must fail the step.
        self.assertIn("grep -q 'HTTP 404'", step)
        self.assertNotIn("|| true", step[step.index("compare/$sha"):step.index("fetch --no-tags --depth=1 --filter=blob:none origin \"$sha\"")])
        for relation in ("ahead", "identical"):
            self.assertIn(f'"{relation}"', step)

    def test_vault_token_goes_only_to_the_members_step(self):
        for name, step in workflow_steps().items():
            if name != "List docs team members":
                with self.subTest(name):
                    self.assertNotIn("steps.token.outputs", step)

    def test_only_docs_actions_is_checked_out(self):
        for step in workflow_steps().values():
            if "actions/checkout" in step:
                self.assertIn("repository: elastic/docs-actions", step)
            self.assertNotIn("download-artifact", step)


if __name__ == "__main__":
    unittest.main()
