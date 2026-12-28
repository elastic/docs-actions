import json
import os
import subprocess
import tempfile
import unittest

import approval
import later_commits

PAGE = "---\nnavigation_title: A\n---\n# A\n\n" + "".join(f"Line {i}.\n" for i in range(40))


class Repo:
    """A throwaway git repository with a PR branch. Commits are made through git itself."""

    def __init__(self, root):
        self.root = root
        self.env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull}
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True, text=True, env=self.env).stdout.strip()

    def commit(self, files, message="c"):
        for path, text in files.items():
            full = os.path.join(self.root, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as f:
                f.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")


def run_later(repo, head, reviews, pr_files):
    """Run the script the way the workflow does and return its map."""
    with tempfile.TemporaryDirectory() as d:
        paths = {name: os.path.join(d, name + ".json") for name in ("reviews", "files", "out")}
        for name, value in (("reviews", reviews), ("files", pr_files)):
            with open(paths[name], "w", encoding="utf-8") as f:
                json.dump(value, f)
        code = later_commits.main(["--repo-root", repo.root, "--head-sha", head, "--pr-number", "7",
                                   "--reviews", paths["reviews"], "--files", paths["files"], "--output", paths["out"]])
        assert code == 0
        with open(paths["out"], encoding="utf-8") as f:
            return json.load(f)


def approve(commit, login="reviewer1"):
    return {"login": login, "state": "APPROVED", "commit": commit}


def modified(path):
    return {"filename": path, "status": "modified"}


def added(path):
    return {"filename": path, "status": "added"}


class StillCountingTest(unittest.TestCase):
    A = {"login": "reviewer1", "commit": "old"}

    def test_approval_of_the_head_stays_without_a_classification(self):
        kept, cancelled = approval.still_counting([{"login": "r", "commit": "head"}], "head", {})
        self.assertEqual((len(kept), cancelled), (1, []))

    def test_full_review_after_the_approval_cancels_it(self):
        kept, cancelled = approval.still_counting([self.A], "head", {"old": {"tier": "full"}})
        self.assertEqual(kept, [])
        self.assertIn("need full review", cancelled[0]["reason"])

    def test_the_cancel_reason_names_what_triggered_full_review(self):
        later = {"old": {"tier": "full", "reasons": [{"id": "new-page"}, {"id": "applies-to-modified"}, {"id": "new-page"}]}}
        _, cancelled = approval.still_counting([self.A], "head", later)
        self.assertEqual(cancelled[0]["reason"], "the commits pushed after it need full review: applies-to-modified, new-page")

    def test_light_review_after_the_approval_keeps_it(self):
        for tier in ("light", "skip"):
            with self.subTest(tier):
                kept, cancelled = approval.still_counting([self.A], "head", {"old": {"tier": tier}})
                self.assertEqual((kept, cancelled), ([self.A], []))

    def test_missing_commit_or_failed_classification_cancels_it(self):
        for later in ({}, {"old": None}):
            with self.subTest(later):
                kept, cancelled = approval.still_counting([self.A], "head", later)
                self.assertEqual(kept, [])
                self.assertIn("gone", cancelled[0]["reason"])

    def test_each_approval_is_judged_by_its_own_commit(self):
        approvals = [{"login": "a", "commit": "c1"}, {"login": "b", "commit": "c2"}]
        kept, cancelled = approval.still_counting(approvals, "head", {"c1": {"tier": "full"}, "c2": {"tier": "light"}})
        self.assertEqual([k["login"] for k in kept], ["b"])
        self.assertEqual([c["login"] for c in cancelled], ["a"])

    def test_cancelled_approval_fails_the_verdict_and_says_why(self):
        reasons = [{"id": "full-review", "detail": ""}]
        verdict = approval.approval_verdict(reasons, [], True, [{"login": "reviewer1"}])
        self.assertEqual(verdict["result"], approval.WOULD_FAIL)
        self.assertIn("approval by reviewer1 was cancelled", verdict["reason"])


class RangeFilesTest(unittest.TestCase):
    def test_parse_name_status(self):
        got = later_commits.parse_name_status("A\0docs/new page.md\0M\0docs/a.md\0")
        self.assertEqual(got, [{"filename": "docs/new page.md", "status": "A"}, {"filename": "docs/a.md", "status": "M"}])

    def test_only_files_that_the_pr_changes_are_kept(self):
        entries = [{"filename": "docs/a.md", "status": "M"}, {"filename": "docs/from-main.md", "status": "A"}]
        self.assertEqual(later_commits.range_files(entries, [modified("docs/a.md")]), entries[:1])

    def test_the_old_name_of_a_pr_rename_is_kept(self):
        # GitHub lists a rename under its new name. With --no-renames the range shows
        # the deletion under the old name, and that deletion must stay.
        entries = [{"filename": "docs/a.md", "status": "D"}, {"filename": "docs/_snippets/a.md", "status": "A"}]
        renamed = [{"filename": "docs/_snippets/a.md", "status": "renamed", "previous_filename": "docs/a.md"}]
        self.assertEqual(later_commits.range_files(entries, renamed), entries)


class ApprovedCommitsTest(unittest.TestCase):
    def test_only_the_latest_approvals_of_other_commits_are_checked(self):
        reviews = [approve("c1"), approve("c2", "writer2"), {"login": "writer2", "state": "CHANGES_REQUESTED", "commit": "c3"},
                   approve("head", "writer3")]
        self.assertEqual(later_commits.approved_commits(reviews, "head"), ["c1"])


class LaterCommitsTest(unittest.TestCase):
    """Real git history. The four cases are the ones in the issue."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Repo(tmp.name)
        self.repo.commit({"docs/a.md": PAGE}, "base")
        self.repo.git("switch", "-q", "-c", "pr")
        self.approved = self.repo.commit({"docs/a.md": PAGE.replace("Line 3.", "Line three.")}, "pr work")

    def later_for(self, head, pr_files):
        """The approved commit's entry in the map. None means the range could not be classified,
        which still_counting treats as a cancel, so no test may pass on it by accident."""
        later = run_later(self.repo, head, [approve(self.approved)], pr_files)
        self.assertEqual(list(later), [self.approved])
        self.assertIsNotNone(later[self.approved], "the range could not be classified")
        return later[self.approved]

    def tier(self, head, pr_files):
        return self.later_for(head, pr_files)["tier"]

    def assert_kept(self, head, pr_files):
        later = {self.approved: self.later_for(head, pr_files)}
        kept, cancelled = approval.still_counting([{"login": "reviewer1", "commit": self.approved}], head, later)
        self.assertEqual((len(kept), cancelled), (1, []), later)

    def add_new_page(self):
        """Push a new page. Returns the head and the PR's files."""
        head = self.repo.commit({"docs/new.md": "---\nnavigation_title: N\n---\n# N\n"}, "new page")
        return head, [modified("docs/a.md"), added("docs/new.md")]

    def test_approve_then_new_page_is_cancelled(self):
        self.assertEqual(self.tier(*self.add_new_page()), "full")

    def test_approve_then_typo_fix_is_kept(self):
        head = self.repo.commit({"docs/a.md": PAGE.replace("Line 3.", "Line three.").replace("Line 4.", "Line four.")}, "typo")
        self.assert_kept(head, [modified("docs/a.md")])

    def test_approve_then_update_from_main_is_kept(self):
        self.repo.git("switch", "-q", "main")
        # Main adds six pages, more than large-scope allows, and none of them is in the PR.
        self.repo.commit({f"docs/main-{i}.md": f"---\nnavigation_title: M{i}\n---\n# M{i}\n" for i in range(6)}, "main moves")
        self.repo.git("switch", "-q", "pr")
        self.repo.git("merge", "-q", "--no-ff", "-m", "update from main", "main")
        head = self.repo.git("rev-parse", "HEAD")
        self.assert_kept(head, [modified("docs/a.md")])

    def test_approve_then_move_page_to_snippets_is_cancelled(self):
        os.makedirs(os.path.join(self.repo.root, "docs", "_snippets"), exist_ok=True)
        self.repo.git("mv", "docs/a.md", "docs/_snippets/a.md")
        self.repo.git("commit", "-q", "-m", "move to snippets")
        head = self.repo.git("rev-parse", "HEAD")
        renamed = [{"filename": "docs/_snippets/a.md", "status": "renamed", "previous_filename": "docs/a.md"}]
        self.assertEqual(self.tier(head, renamed), "full")

    def test_approve_then_force_push_is_cancelled(self):
        head = self.repo.commit({"docs/a.md": PAGE + "More.\n"}, "after force-push")
        gone = "f" * 40  # an approved commit that the repository no longer has
        later = run_later(self.repo, head, [approve(gone)], [modified("docs/a.md")])
        self.assertEqual(later, {gone: None})  # still_counting cancels on None, see StillCountingTest

    def test_end_to_end_verdict(self):
        head, files = self.add_new_page()
        reviews = [approve(self.approved)]
        later = run_later(self.repo, head, reviews, files)
        full = {"tier": "full", "computed_tier": "full", "override": None, "reasons": []}
        pr = {"number": 7, "head_sha": head, "author": "writer1"}
        decision = approval.evaluate(pr, frozenset({"writer1", "reviewer1"}), full, [], "dry-run", "x", "docs", reviews, later)
        self.assertEqual(decision["verdict"], approval.WOULD_FAIL)
        self.assertEqual(decision["approvals"], [])
        self.assertEqual([c["login"] for c in decision["cancelled_approvals"]], ["reviewer1"])
        self.assertEqual(decision["state"], "success")


if __name__ == "__main__":
    unittest.main()
