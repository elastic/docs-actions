import csv
import os
import tempfile
import unittest

import approval
import backtest
import classify
from test_later_commits import PAGE, Repo

TEAM = "docs"
MEMBERS = frozenset({"writer1", "reviewer1"})
NEW_PAGE = PAGE.replace("navigation_title: A", "navigation_title: N")  # a page of realistic size, so a one-word fix is a small change


def node(**overrides):
    """A merged PR as the GraphQL search returns it."""
    base = {
        "number": 7, "mergedAt": "2026-12-01T10:00:00Z", "headRefOid": "h" * 40,
        "author": {"login": "writer1", "__typename": "User"}, "mergeCommit": {"oid": "m" * 40},
        "labels": {"nodes": [{"name": "docs"}]},
        "reviews": {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"author": {"login": "reviewer1"}, "state": "APPROVED", "commit": {"oid": "c" * 40}},
            {"author": None, "state": "COMMENTED", "commit": None}]},
        "timelineItems": {"pageInfo": {"hasNextPage": False}, "nodes": [
            {"__typename": "LabeledEvent", "actor": {"login": "reviewer1"}, "label": {"name": "review: light"}},
            {"__typename": "UnlabeledEvent", "actor": None, "label": {"name": "x"}}]},
    }
    return {**base, **overrides}


class NormalizeTest(unittest.TestCase):
    def test_a_search_node_becomes_a_record(self):
        pr = backtest.normalize(node())
        self.assertEqual((pr["number"], pr["author"], pr["is_bot"], pr["head_sha"], pr["merge_sha"]), (7, "writer1", False, "h" * 40, "m" * 40))
        self.assertEqual(pr["labels"], ["docs"])
        self.assertEqual(pr["label_events"][0], {"event": "labeled", "label": "review: light", "actor": "reviewer1"})
        self.assertEqual(pr["label_events"][1]["event"], "unlabeled")
        self.assertEqual(pr["reviews"][0], {"login": "reviewer1", "state": "APPROVED", "commit": "c" * 40})
        self.assertIsNone(pr["reviews"][1]["login"])  # a deleted account
        self.assertFalse(pr["truncated"])

    def test_bot_deleted_author_and_truncation(self):
        pr = backtest.normalize(node(author={"login": "dependabot", "__typename": "Bot"}))
        self.assertTrue(pr["is_bot"])
        self.assertEqual(backtest.normalize(node(author=None))["author"], "ghost")
        more = node(reviews={"pageInfo": {"hasNextPage": True}, "nodes": []})
        self.assertTrue(backtest.normalize(more)["truncated"])


class SummaryTest(unittest.TestCase):
    def row(self, **kw):
        return {"number": 1, "author": "a", "is_bot": False, "needs_approval": True, "blocked": False, "cause": "",
                "reasons": [], "saved": False, "truncated": False, "error": "", **kw}

    def test_counts_add_up_and_errors_are_reported(self):
        rows = [
            self.row(needs_approval=False, saved=True),
            self.row(needs_approval=False),
            self.row(),  # needs an approval and has one
            self.row(blocked=True, cause=backtest.NO_APPROVAL, reasons=["full-review", "author-not-docs-member"]),
            self.row(blocked=True, cause=backtest.CANCELLED_LATER, reasons=["full-review"]),
            self.row(error="boom", blocked=False),
        ]
        s = backtest.summarize(rows)
        self.assertEqual((s["rows"], s["errors"]), (6, 1))
        self.assertEqual((s["needs_none"], s["saved"], s["needs_approval"], s["would_pass"], s["blocked"]), (2, 1, 3, 1, 2))
        self.assertEqual(s["blocked_by_cause"], {backtest.NO_APPROVAL: 1, backtest.CANCELLED_LATER: 1})
        self.assertEqual(s["blocked_by_reason"], {"full-review": 2, "author-not-docs-member": 1})
        # Every PR is in exactly one bucket, so nothing is lost between the lines of the log.
        self.assertEqual(s["needs_none"] + s["needs_approval"] + s["errors"], s["rows"])

    def test_the_log_says_that_membership_is_todays(self):
        text = backtest.render_summary(backtest.summarize([self.row()]), "o/r", "2026-09-01", "2026-12-01", TEAM)
        self.assertIn("today's membership", text)
        self.assertIn("not the membership at merge time", text)


class BlockedCauseTest(unittest.TestCase):
    def decision(self, cancelled=()):
        return {"cancelled_approvals": [{"login": "r", "reason": reason} for reason in cancelled]}

    def test_each_cause(self):
        self.assertEqual(backtest.blocked_cause(self.decision(), []), backtest.NO_APPROVAL)
        self.assertEqual(backtest.blocked_cause(self.decision(), ["writer1"]), backtest.NOT_COUNTING)
        self.assertEqual(backtest.blocked_cause(self.decision(["the commits pushed after it need full review"]), ["r"]), backtest.CANCELLED_LATER)
        self.assertEqual(backtest.blocked_cause(self.decision(["the approved commit is gone or the later commits could not be classified"]), ["r"]), backtest.CANCELLED_GONE)


class ChangedFilesTest(unittest.TestCase):
    def test_a_rename_carries_both_names(self):
        with tempfile.TemporaryDirectory() as d:
            repo = Repo(d)
            base = repo.commit({"docs/a.md": PAGE})
            repo.git("mv", "docs/a.md", "docs/b.md")
            repo.git("commit", "-q", "-m", "move")
            files = backtest.changed_files(d, base, repo.git("rev-parse", "HEAD"))
        self.assertEqual(len(files), 1)
        self.assertEqual((files[0]["filename"], files[0]["previous_filename"]), ("docs/b.md", "docs/a.md"))
        self.assertTrue(files[0]["status"].startswith("R"))


class ProcessPrTest(unittest.TestCase):
    """The real rules over real git history. Each PR is squash-merged into main."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Repo(tmp.name)
        self.repo.commit({"docs/a.md": PAGE}, "base")
        self.repo.git("switch", "-q", "-c", "pr")
        self.reader = classify.GitReader(tmp.name)
        self.addCleanup(self.reader.close)

    def pr(self, commits, reviews, author="writer1", labels=(), events=()):
        """Push the commits on the PR branch, squash-merge it, and return the PR record."""
        shas = [self.repo.commit(files, f"c{i}") for i, files in enumerate(commits)]
        self.repo.git("switch", "-q", "main")
        self.repo.git("merge", "-q", "--squash", "pr")
        self.repo.git("commit", "-q", "-m", "squash")
        merge = self.repo.git("rev-parse", "HEAD")
        return {"number": 7, "author": author, "is_bot": False, "merged_at": "2026-12-01", "head_sha": shas[-1], "merge_sha": merge,
                "labels": list(labels), "label_events": list(events), "truncated": False,
                "reviews": [{"login": login, "state": state, "commit": shas[at]} for login, state, at in reviews]}

    def replay(self, pr):
        return backtest.process_pr(pr, self.repo.root, MEMBERS, classify.load_config(None), None, self.reader, TEAM)

    TYPO = {"docs/a.md": PAGE.replace("Line 3.", "Line three.")}
    PAGE_ADDED = {"docs/new.md": NEW_PAGE}

    def test_light_change_that_still_got_an_approval_is_the_saving(self):
        row = self.replay(self.pr([self.TYPO], [("reviewer1", "APPROVED", 0)]))
        self.assertEqual((row["needs_approval"], row["blocked"], row["saved"], row["verdict"]), (False, False, True, approval.WOULD_PASS))

    def test_light_change_without_an_approval_saves_nothing(self):
        row = self.replay(self.pr([self.TYPO], []))
        self.assertEqual((row["needs_approval"], row["blocked"], row["saved"]), (False, False, False))

    def test_non_docs_author_without_an_approval_is_blocked(self):
        row = self.replay(self.pr([self.TYPO], [], author="outsider"))
        self.assertEqual((row["blocked"], row["cause"], row["reasons"]), (True, backtest.NO_APPROVAL, ["author-not-docs-member"]))

    def test_full_review_with_only_the_authors_approval_is_blocked(self):
        row = self.replay(self.pr([self.PAGE_ADDED], [("writer1", "APPROVED", 0)]))
        self.assertEqual((row["blocked"], row["cause"], row["actual"]), (True, backtest.NOT_COUNTING, ["writer1"]))

    def test_full_review_approved_by_a_member_at_the_head_would_pass(self):
        row = self.replay(self.pr([self.PAGE_ADDED], [("reviewer1", "APPROVED", 0)]))
        self.assertEqual((row["needs_approval"], row["blocked"], row["counting"], row["saved"]), (True, False, ["reviewer1"], False))

    def test_approval_cancelled_by_a_later_page_is_blocked_with_that_cause(self):
        row = self.replay(self.pr([self.TYPO, self.PAGE_ADDED], [("reviewer1", "APPROVED", 0)]))
        self.assertEqual((row["blocked"], row["cause"]), (True, backtest.CANCELLED_LATER))
        self.assertEqual(row["counting"], [])
        self.assertIn("reviewer1", row["cancelled"][0])

    def test_approval_kept_after_a_later_typo_fix(self):
        fix = {"docs/new.md": NEW_PAGE.replace("Line 3.", "Line three.")}
        row = self.replay(self.pr([self.PAGE_ADDED, fix], [("reviewer1", "APPROVED", 0)]))
        self.assertEqual((row["blocked"], row["counting"]), (False, ["reviewer1"]))

    def test_light_label_from_another_member_lowers_a_full_review(self):
        events = [{"event": "labeled", "label": "review: light", "actor": "reviewer1"}]
        row = self.replay(self.pr([self.PAGE_ADDED], [], labels=["review: light"], events=events))
        self.assertEqual((row["tier"], row["needs_approval"]), ("light", False))

    def test_force_pushed_commit_that_the_clone_still_has_is_cancelled_as_gone(self):
        # The old commit stays in the clone, as it can on GitHub, but the head no longer descends from it.
        old = self.repo.commit(self.PAGE_ADDED, "before the force-push")
        self.repo.git("reset", "-q", "--hard", "HEAD~1")
        pr = self.pr([self.TYPO], [], author="outsider")
        pr["reviews"] = [{"login": "reviewer1", "state": "APPROVED", "commit": old}]
        self.assertTrue(backtest.run("git", "-C", self.repo.root, "cat-file", "-e", old, check=False).returncode == 0)
        row = self.replay(pr)
        self.assertEqual((row["blocked"], row["cause"]), (True, backtest.CANCELLED_GONE))

    def test_approved_commit_missing_from_the_clone_is_cancelled_as_gone(self):
        pr = self.pr([self.TYPO], [])
        pr["reviews"] = [{"login": "reviewer1", "state": "APPROVED", "commit": "f" * 40}]
        pr["author"] = "outsider"  # needs an approval, and the only one points at a commit that is not in the history
        row = self.replay(pr)
        self.assertEqual((row["blocked"], row["cause"]), (True, backtest.CANCELLED_GONE))


class CsvTest(unittest.TestCase):
    def test_lists_are_joined_and_error_rows_are_kept(self):
        rows = [{"number": 1, "author": "a", "reasons": ["x", "y"], "blocked": True, "error": ""},
                {"number": 2, "author": "b", "error": "boom"}]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "out.csv")
            backtest.write_csv(path, rows)
            with open(path, newline="", encoding="utf-8") as f:
                got = list(csv.DictReader(f))
        self.assertEqual([r["number"] for r in got], ["1", "2"])
        self.assertEqual(got[0]["reasons"], "x;y")
        self.assertEqual(got[1]["error"], "boom")


if __name__ == "__main__":
    unittest.main()
