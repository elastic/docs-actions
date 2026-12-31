#!/usr/bin/env python3

# Licensed to Elasticsearch B.V under one or more agreements.
# Elasticsearch B.V licenses this file to you under the Apache 2.0 License.
# See the LICENSE file in the project root for more information

"""Tests for report/post_report.py — which comment gets created, updated, or left alone."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import post_report  # noqa: E402

BOT = "github-actions[bot]"


def _results(message="Use 'an' instead of 'a'.", path="docs/guide.md"):
    return {
        "summary": {"errors": 1, "warnings": 0, "suggestions": 0},
        "issues": [
            {"path": path, "line": 42, "rule": "Elastic.Articles", "severity": "error", "message": message}
        ],
    }


def _comment(comment_id, body, author="github-actions", minimized=False):
    return {"databaseId": comment_id, "body": body, "isMinimized": minimized, "author": {"login": author}}


class FakeApi:
    """Stands in for GitHub: serves PR comments in pages and records writes."""

    def __init__(self, comments=(), viewer=BOT, page_size=100):
        self.comments = list(comments)
        self.viewer = viewer
        self.page_size = page_size
        self.writes = []

    def graphql(self, query, variables):
        start = int(variables["after"] or 0)
        end = start + self.page_size
        return {
            "viewer": {"login": self.viewer},
            "repository": {
                "pullRequest": {
                    "comments": {
                        "nodes": self.comments[start:end],
                        "pageInfo": {"endCursor": str(end), "hasNextPage": end < len(self.comments)},
                    }
                }
            },
        }

    def rest(self, method, path, payload):
        self.writes.append((method, path, payload["body"]))
        return {}


def _run(api, data=None, pr="7", raw=None):
    """Run the CLI against a temp vale_results.json and return its exit code."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "vale_results.json")
        with open(path, "w", encoding="utf-8") as f:
            f.write(raw if raw is not None else json.dumps(data or _results()))
        return post_report.main(["--input", path, "--repo", "owner/repo", "--pr", pr], api=api)


class TestPostReport(unittest.TestCase):

    def test_first_report_creates_a_comment(self):
        api = FakeApi()
        self.assertEqual(_run(api), 0)
        self.assertEqual(len(api.writes), 1)
        method, path, body = api.writes[0]
        self.assertEqual((method, path), ("POST", "/repos/owner/repo/issues/7/comments"))
        self.assertIn("Elastic Docs Style Checker (Vale)", body)

    def test_comment_starts_with_the_constant_marker(self):
        for data in (_results(), {"summary": {"errors": 0, "warnings": 0, "suggestions": 0}, "issues": []}):
            api = FakeApi()
            _run(api, data)
            self.assertEqual(api.writes[0][2].split("\n")[0], post_report.MARKER)

    def test_changed_report_updates_the_existing_comment(self):
        api = FakeApi([_comment(11, f"{post_report.MARKER}\nold report")])
        self.assertEqual(_run(api), 0)
        self.assertEqual([(m, p) for m, p, _ in api.writes], [("PATCH", "/repos/owner/repo/issues/comments/11")])

    def test_unchanged_report_writes_nothing(self):
        first = FakeApi()
        _run(first)
        api = FakeApi([_comment(11, first.writes[0][2])])
        self.assertEqual(_run(api), 0)
        self.assertEqual(api.writes, [])

    def test_comment_from_the_old_sticky_action_is_updated_not_duplicated(self):
        api = FakeApi([_comment(11, f"## Elastic Docs Style Checker (Vale)\n{post_report.LEGACY_MARKER}")])
        _run(api)
        self.assertEqual([(m, p) for m, p, _ in api.writes], [("PATCH", "/repos/owner/repo/issues/comments/11")])

    def test_someone_elses_comment_with_the_marker_is_never_edited(self):
        api = FakeApi([_comment(11, f"{post_report.MARKER}\nplanted", author="mallory")])
        _run(api)
        self.assertEqual([(m, p) for m, p, _ in api.writes], [("POST", "/repos/owner/repo/issues/7/comments")])

    def test_minimized_comment_is_not_reused(self):
        api = FakeApi([_comment(11, f"{post_report.MARKER}\nold", minimized=True)])
        _run(api)
        self.assertEqual(api.writes[0][0], "POST")

    def test_existing_comment_is_found_beyond_the_first_page(self):
        others = [_comment(i, "chatter", author="someone") for i in range(1, 6)]
        api = FakeApi(others + [_comment(99, f"{post_report.MARKER}\nold")], page_size=2)
        _run(api)
        self.assertEqual([(m, p) for m, p, _ in api.writes], [("PATCH", "/repos/owner/repo/issues/comments/99")])

    def test_custom_token_account_matches_its_own_comments(self):
        api = FakeApi([_comment(11, f"{post_report.MARKER}\nold", author="docs-bot")], viewer="docs-bot")
        _run(api)
        self.assertEqual(api.writes[0][0], "PATCH")

    def test_missing_pr_number_posts_nothing_and_succeeds(self):
        for pr in ("", "null", "12 34", "7\n"):
            api = FakeApi()
            self.assertEqual(_run(api, pr=pr), 0)
            self.assertEqual(api.writes, [])

    def test_invalid_results_post_nothing_and_fail(self):
        bad = _results()
        bad["extra"] = "x"
        for raw in ("/test\nnot json", json.dumps(bad)):
            api = FakeApi()
            self.assertEqual(_run(api, raw=raw), 1)
            self.assertEqual(api.writes, [])

    def test_no_artifact_value_can_start_a_line_in_the_comment(self):
        payloads = ["x\n/test", "x\r/test", "x\r\n/test", "x\u2028/test", "x\u2029/test", "x\x85/test", "x\x0b/test"]
        for payload in payloads:
            api = FakeApi()
            self.assertEqual(_run(api, _results(message=payload, path=f"docs/{payload}.md")), 0)
            lines = api.writes[0][2].splitlines()
            self.assertFalse([line for line in lines if line.startswith("/test")], repr(payload))
            rows = [line for line in lines if "/test" in line]
            self.assertEqual(len(rows), 1, repr(payload))
            self.assertTrue(rows[0].startswith("| "), repr(payload))


if __name__ == '__main__':
    unittest.main()

# canary
# canary 2
