#!/usr/bin/env python3

# Licensed to Elasticsearch B.V under one or more agreements.
# Elasticsearch B.V licenses this file to you under the Apache 2.0 License.
# See the LICENSE file in the project root for more information

"""
Post Report - Render vale_results.json and post it as one PR comment.

The artifact from the lint workflow carries data only.  This script owns the
whole comment: it validates the JSON, renders the body from the template in
render_report.py, and creates or updates a single comment on the pull request.
No file from the artifact is ever posted as-is.
"""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import render_report  # noqa: E402


MARKER = "<!-- elastic-vale-results -->"
# Marker that marocchino/sticky-pull-request-comment appended to the comments
# this action posted before it posted them itself.  Matching it lets open PRs
# keep one comment instead of getting a second one.
LEGACY_MARKER = "<!-- Sticky Pull Request Commentelastic-vale-results -->"

REPO_PATTERN = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
PR_PATTERN = re.compile(r'[0-9]+')

COMMENTS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  viewer { login }
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      comments(first: 100, after: $after) {
        nodes { databaseId isMinimized body author { login } }
        pageInfo { endCursor hasNextPage }
      }
    }
  }
}
"""


class ApiError(Exception):
    """A GitHub API call failed."""


class GitHubApi:
    """The two GitHub calls this script needs: one GraphQL query, REST writes."""

    def __init__(self, token: str, rest_url: str, graphql_url: str):
        self._token = token
        self._rest_url = rest_url.rstrip('/')
        self._graphql_url = graphql_url

    def _send(self, method: str, url: str, payload: dict) -> dict:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode('utf-8'),
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "elastic-docs-actions-vale-report",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            detail = e.read().decode('utf-8', errors='replace')[:500]
            raise ApiError(f"{method} {url} returned HTTP {e.code}: {detail}") from e
        except (urllib.error.URLError, ValueError) as e:
            raise ApiError(f"{method} {url} failed: {e}") from e

    def graphql(self, query: str, variables: dict) -> dict:
        result = self._send("POST", self._graphql_url, {"query": query, "variables": variables})
        if result.get("errors"):
            raise ApiError(f"GraphQL query failed: {result['errors']}")
        return result["data"]

    def rest(self, method: str, path: str, payload: dict) -> dict:
        return self._send(method, f"{self._rest_url}{path}", payload)


def build_body(data: dict, repo: str, pr: str) -> str:
    """Return the comment body.  Its first line is always the constant marker."""
    return f"{MARKER}\n{render_report.render(data, repo, pr)}"


def find_existing(comments: list, viewer_login: str):
    """Return this action's earlier comment on the PR, or None.

    A comment counts only when the token's own account wrote it, so a comment
    that someone else posted with the marker in it is never edited.
    """
    own_login = viewer_login.replace("[bot]", "")
    for comment in comments:
        author = (comment.get("author") or {}).get("login")
        body = comment.get("body") or ""
        if author != own_login or comment.get("isMinimized"):
            continue
        if MARKER in body or LEGACY_MARKER in body:
            return comment
    return None


def fetch_comments(api, repo: str, pr: int):
    """Return (viewer login, every comment on the PR)."""
    owner, name = repo.split('/', 1)
    comments = []
    after = None
    while True:
        data = api.graphql(COMMENTS_QUERY, {"owner": owner, "name": name, "number": pr, "after": after})
        pull_request = (data.get("repository") or {}).get("pullRequest")
        if pull_request is None:
            raise ApiError(f"Pull request #{pr} not found in {repo}")
        page = pull_request["comments"]
        comments.extend(node for node in page["nodes"] if node)
        if not page["pageInfo"]["hasNextPage"]:
            return data["viewer"]["login"], comments
        after = page["pageInfo"]["endCursor"]


def sync_comment(api, repo: str, pr: int, body: str) -> str:
    """Make the PR carry exactly one comment with this body.

    Returns "created", "updated", or "unchanged".
    """
    viewer_login, comments = fetch_comments(api, repo, pr)
    existing = find_existing(comments, viewer_login)
    if existing is None:
        api.rest("POST", f"/repos/{repo}/issues/{pr}/comments", {"body": body})
        return "created"
    if (existing.get("body") or "").strip() == body.strip():
        return "unchanged"
    api.rest("PATCH", f"/repos/{repo}/issues/comments/{existing['databaseId']}", {"body": body})
    return "updated"


def main(argv=None, api=None) -> int:
    parser = argparse.ArgumentParser(description="Render Vale results and post them as a PR comment")
    parser.add_argument("--input", required=True, help="Path to vale_results.json")
    parser.add_argument("--repo", required=True, help="GitHub repository (owner/repo)")
    parser.add_argument("--pr", required=True, help="PR number")
    args = parser.parse_args(argv)

    if not PR_PATTERN.fullmatch(args.pr):
        print(f"::notice::No pull request number ({args.pr!r}) - not posting a comment")
        return 0
    if not REPO_PATTERN.fullmatch(args.repo):
        print(f"::error::Invalid repository: {args.repo!r}", file=sys.stderr)
        return 1

    try:
        data = render_report.load_results(args.input)
    except render_report.ResultsError as e:
        for err in e.errors:
            print(f"::error::{err}", file=sys.stderr)
        return 1

    body = build_body(data, args.repo, args.pr)

    if api is None:
        token = os.environ.get("GITHUB_TOKEN", "")
        if not token:
            print("::error::GITHUB_TOKEN is not set", file=sys.stderr)
            return 1
        api = GitHubApi(
            token,
            os.environ.get("GITHUB_API_URL", "https://api.github.com"),
            os.environ.get("GITHUB_GRAPHQL_URL", "https://api.github.com/graphql"),
        )

    try:
        outcome = sync_comment(api, args.repo, int(args.pr), body)
    except ApiError as e:
        print(f"::error::{e}", file=sys.stderr)
        return 1

    print(f"Vale comment {outcome} on PR #{args.pr} ({len(data['issues'])} issue(s))")
    return 0


if __name__ == '__main__':
    sys.exit(main())
