# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Mohit Nirmal and FailMatrix contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from datetime import UTC, datetime
from pathlib import Path
from runpy import run_path
from unittest.mock import Mock

import pytest
import yaml

MODULE = run_path(
    str(
        Path(__file__).resolve().parents[1]
        / ".github/scripts/contributor_management.py"
    )
)
assign = MODULE["assignment"]
alice = {"login": "Alice", "type": "User"}
bob = {"login": "Bob", "type": "User"}


def issue(*users, state="open", labels=("help wanted",)):
    return {
        "state": state,
        "assignees": list(users),
        "labels": [{"name": label} for label in labels],
    }


def command(body, user=alice):
    return {"id": 10, "body": body, "user": user, "created_at": "2026-01-01T00:00:00Z"}


@pytest.mark.parametrize(
    ("body", "current", "method", "message"),
    [
        ("/assign", issue(), "POST", "Assigned to you"),
        ("/unassign", issue(alice, bob), "DELETE", "released"),
        ("/assign", issue(bob), None, "already assigned"),
        ("/assign", issue(state="closed"), None, "Choose an open issue"),
        (
            "/assign",
            issue(labels=("invalid", "help wanted")),
            None,
            "Choose an open issue",
        ),
        ("/unassign", issue(bob), None, "only release your own"),
        ("Can I work on this?", issue(), None, "Use `/assign`"),
    ],
)
def test_assignment(body, current, method, message):
    api = Mock()
    api.comments.return_value = []
    api.request.side_effect = [
        current,
        [],
        issue(alice) if method == "POST" else issue(bob),
    ]
    assert assign(api, 42, command(body))
    assert message in api.comment.call_args.args[1]
    if method:
        assert api.request.call_args.args == (
            "issues/42/assignees",
            method,
            {"assignees": ["Alice"]},
        )
    else:
        assert api.request.call_count == 1


def test_bot_user_and_repeated_commands():
    api = Mock()
    assert not assign(api, 42, command("/assign", {"login": "bot", "type": "Bot"}))
    assert not assign(
        api, 42, command("/assign", {"login": "../other", "type": "User"})
    )
    api.comments.assert_not_called()
    marker = "<!-- failmatrix:assignment-command:10 -->"
    api.comments.return_value = [{"user": alice, "body": marker}]
    api.request.side_effect = [issue(bob)]
    assert assign(api, 42, command("/assign"))
    api.comments.return_value = [
        {"user": {"login": "github-actions[bot]"}, "body": marker}
    ]
    api.request.reset_mock()
    api.comment.reset_mock()
    assert not assign(api, 42, command("/assign"))
    api.request.assert_not_called()
    api.comment.assert_not_called()


def pull(number, body, user=alice, sha="a" * 40):
    return {"number": number, "body": body, "user": user, "head": {"sha": sha}}


def test_same_repository_issue_references_ignore_examples_and_other_repos():
    body = (
        "<!-- Fixes #40\nFixes #41 -->\n"
        "```text\nFixes #42\n```\n"
        "> Fixes #43\nFixes other/repo#44\n"
        "Issue: #45\nFixes https://github.com/owner/repo/issues/46\n"
        "Closes OWNER/REPO#47."
    )
    assert MODULE["issue_references"](body, "owner/repo") == {45, 46, 47}


def test_pr_eligibility_blocks_missing_invalid_and_duplicate_issues():
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = lambda path: (
        issue(alice) if path == "issues/7" else issue(alice, state="closed")
    )
    pulls = [
        pull(1, None),
        pull(2, "Fixes #8"),
        pull(3, "Fixes #7", bob),
        pull(4, "Fixes #7"),
        pull(5, "Fixes #7"),
    ]
    results = MODULE["evaluate"](api, pulls)
    assert [result[0] for result in results.values()] == [
        False,
        False,
        False,
        True,
        False,
    ]
    assert "PR #4" in results[5][1]
    assert MODULE["eligibility_statuses"](pulls, results)["a" * 40][0] is False


def test_exception_requires_current_maintainer_access_and_can_be_revoked():
    api = Mock(repo="owner/repo")
    candidate = pull(42, None)
    grant = {
        "body": "/eligibility-exception Docs-only change",
        "user": bob,
        "author_association": "COLLABORATOR",
    }
    api.comments.return_value = [grant]
    api.request.return_value = {"role_name": "write"}
    assert not MODULE["evaluate"](api, [candidate])[42][0]
    api.request.return_value = {"role_name": "maintain"}
    assert MODULE["evaluate"](api, [candidate])[42][0]
    api.comments.return_value = [
        grant,
        {"body": "/eligibility-normal", "user": {"login": "owner", "type": "User"}},
    ]
    assert not MODULE["evaluate"](api, [candidate])[42][0]


@pytest.mark.parametrize(
    ("claim_actor", "comment_date", "linked_state", "open_refs", "action"),
    [
        ("github-actions[bot]", None, None, set(), "reminder"),
        ("github-actions[bot]", "2026-01-15T00:00:00Z", None, set(), "release"),
        ("github-actions[bot]", "2026-01-29T12:00:00Z", None, set(), None),
        ("github-actions[bot]", None, "OPEN", set(), None),
        ("github-actions[bot]", None, None, {42}, None),
        ("owner", None, None, set(), None),
    ],
)
def test_inactivity_warns_before_releasing_only_idle_self_claims(
    claim_actor, comment_date, linked_state, open_refs, action
):
    api = Mock(repo="owner/repo")
    saved = {**issue(alice), "number": 42}
    event = {
        "event": "assigned",
        "id": 123,
        "assignee": alice,
        "actor": {"login": claim_actor},
        "created_at": "2026-01-01T00:00:00Z",
    }
    api.request.side_effect = lambda path, method="GET", *args, **kwargs: (
        [event]
        if "/timeline" in path
        else []
        if path.startswith("pulls?")
        else issue()
        if method == "DELETE"
        else saved
    )
    api.linked_prs.return_value = {
        "nodes": [{"state": linked_state}] if linked_state else [],
        "pageInfo": {"hasNextPage": False},
    }
    api.comments.return_value = (
        []
        if not comment_date
        else [
            {
                "user": {"login": "github-actions[bot]"},
                "created_at": comment_date,
                "body": "<!-- failmatrix:assignment-reminder:123 -->",
            }
        ]
    )
    now = datetime(2026, 1, 30, tzinfo=UTC)
    assert MODULE["inactivity"](api, saved, open_refs, now) == (action == "release")
    if action:
        assert action in api.comment.call_args.args[-1]
    else:
        api.comment.assert_not_called()


def test_stale_unassign_cannot_remove_a_new_claim():
    api = Mock()
    api.comments.return_value = []
    api.request.side_effect = [
        issue(alice),
        [
            {
                "event": "assigned",
                "assignee": alice,
                "created_at": "2026-01-02T00:00:00Z",
            }
        ],
    ]
    assert assign(api, 42, command("/unassign"))
    assert "fresh command" in api.comment.call_args.args[1]
    assert all(len(call.args) == 1 for call in api.request.call_args_list)


def test_eligibility_refreshes_after_assignment_changes_and_skips_old_status():
    api = Mock(repo="owner/repo")
    candidate = {
        **pull(42, "Fixes #7"),
        "base": {"ref": "main"},
        "merge_commit_sha": "b" * 40,
    }
    saved = {}

    def request(path, method="GET", body=None, **kwargs):
        if path == "pulls?state=open&per_page=100":
            return [candidate]
        if path == "issues/7":
            return issue(alice) if saved else issue()
        if path.startswith("commits/"):
            sha = path.split("/")[1]
            if sha not in states:
                return {"statuses": []}
            return {"statuses": [states[sha]]}
        assert method == "POST" and path.startswith("statuses/")
        assert body["context"] == "contributor-eligibility"
        states[path.split("/")[1]] = {
            **body,
            "creator": {"login": "github-actions[bot]"},
            "created_at": "2026-01-30T00:00:00Z",
        }

    states = {}
    api.comments.return_value = []
    api.request.side_effect = request
    now = datetime(2026, 1, 30, tzinfo=UTC)
    recheck = MODULE["run"]
    recheck(api, "eligibility", "issues", {"action": "unassigned"}, now)
    assert {item["state"] for item in states.values()} == {"failure"}
    saved["assignment"] = True
    recheck(api, "eligibility", "issues", {"action": "assigned"}, now)
    assert {item["state"] for item in states.values()} == {"success"}
    assert set(states) == {"a" * 40, "b" * 40}
    api.request.reset_mock()
    recheck(api, "eligibility", "issues", {"action": "assigned"}, now)
    assert all(len(call.args) == 1 for call in api.request.call_args_list)


def test_management_workflow_only_checks_out_trusted_main():
    path = (
        Path(__file__).resolve().parents[1]
        / ".github/workflows/contributor-management.yml"
    )
    workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert workflow["concurrency"]["queue"] == "max"
    jobs = workflow["jobs"]
    assert jobs["assignments"]["permissions"]["issues"] == "write"
    assert "statuses" not in jobs["assignments"]["permissions"]
    assert jobs["eligibility"]["permissions"]["statuses"] == "write"
    assert jobs["eligibility"]["permissions"]["issues"] == "read"
    for job in jobs.values():
        checkout = job["steps"][0]
        assert checkout["with"] == {
            "ref": "refs/heads/main",
            "persist-credentials": "false",
        }
        assert all("${{" not in step.get("run", "") for step in job["steps"])
