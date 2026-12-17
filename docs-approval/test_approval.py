import json
import os
import tempfile
import unittest

import approval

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


class MembershipTest(unittest.TestCase):
    def test_mapping(self):
        self.assertIs(approval.parse_membership("true"), True)
        self.assertIs(approval.parse_membership("false"), False)
        self.assertIsNone(approval.parse_membership("unknown"))

    def test_rejects_other_values(self):
        with self.assertRaises(ValueError):
            approval.parse_membership("")


class EvaluateTest(unittest.TestCase):
    def test_state_is_always_success(self):
        for member in (True, False, None):
            for mode in approval.MODES:
                d = approval.evaluate(PR, member, mode, "pull_request_target", "docs")
                self.assertEqual(d["state"], "success")

    def test_records_member_and_inputs(self):
        d = approval.evaluate(PR, True, "dry-run", "workflow_run", "docs")
        self.assertEqual(d["pr_number"], 42)
        self.assertEqual(d["head_sha"], "a" * 40)
        self.assertEqual(d["author"], "octocat")
        self.assertIs(d["author_is_docs_member"], True)
        self.assertEqual(d["docs_team"], "docs")
        self.assertEqual(d["trigger"], "workflow_run")
        self.assertEqual(d["schema"], 1)

    def test_description_fits_the_status_limit(self):
        for member in (True, False, None):
            for mode in approval.MODES:
                d = approval.evaluate(PR, member, mode, "x", "docs")
                self.assertLessEqual(len(d["description"]), 140)

    def test_description_says_what_is_known(self):
        self.assertIn("is a docs team member", approval.describe(True, "enforce"))
        self.assertIn("not a docs team member", approval.describe(False, "enforce"))
        self.assertIn("unknown", approval.describe(None, "enforce"))
        self.assertIn("dry-run", approval.describe(True, "dry-run"))
        self.assertNotIn("dry-run", approval.describe(True, "enforce"))


class CliTest(unittest.TestCase):
    def run_cli(self, pr, membership, mode):
        with tempfile.TemporaryDirectory() as d:
            pr_path = os.path.join(d, "pr.json")
            with open(pr_path, "w", encoding="utf-8") as f:
                json.dump(pr, f)
            out = os.path.join(d, "decision.json")
            summary = os.path.join(d, "summary.md")
            code = approval.main([
                "--pr", pr_path, "--membership", membership, "--mode", mode,
                "--trigger", "workflow_dispatch", "--docs-team", "docs",
                "--output", out, "--summary", summary,
            ])
            decision = summary_text = None
            if code == 0:
                with open(out, encoding="utf-8") as f:
                    decision = json.load(f)
                with open(summary, encoding="utf-8") as f:
                    summary_text = f.read()
            return code, decision, summary_text

    def test_writes_decision_and_summary(self):
        code, decision, summary = self.run_cli(PR, "false", "")
        self.assertEqual(code, 0)
        self.assertEqual(decision["mode"], "dry-run")
        self.assertIs(decision["author_is_docs_member"], False)
        self.assertIn("PR #42", summary)
        self.assertIn("Dry run", summary)

    def test_enforce_summary_has_no_dry_run_note(self):
        code, _, summary = self.run_cli(PR, "true", "enforce")
        self.assertEqual(code, 0)
        self.assertNotIn("Dry run", summary)

    def test_bad_mode_fails(self):
        code, _, _ = self.run_cli(PR, "true", "bogus")
        self.assertEqual(code, 1)

    def test_bad_membership_fails(self):
        code, _, _ = self.run_cli(PR, "maybe", "")
        self.assertEqual(code, 1)

    def test_missing_pr_field_fails(self):
        code, _, _ = self.run_cli({"number": 1, "head_sha": "", "author": "x"}, "true", "")
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
