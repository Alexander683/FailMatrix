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
        ("/assign", issue(), None, "command is retired"),
        ("/unassign", issue(alice, bob), "DELETE", "released"),
        ("/unassign", issue(bob), None, "only release your own"),
        ("I want to work on this issue..", issue(), None, "Contributor interest"),
    ],
)
def test_assignment(body, current, method, message):
    api = Mock()
    api.comments.return_value = []
    api.request.side_effect = [
        current,
        [],
        issue(bob),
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


def opted_in():
    return {
        **issue(labels=("bug", "help wanted")),
        "user": alice,
        "created_at": "2026-01-01T00:00:00Z",
        "body": "### Contributor interest\n\n- [X] I would like to work on this issue.",
    }


@pytest.mark.parametrize("action", ["opened", "labeled", "unassigned"])
def test_interest_events_only_assign_on_open_or_eligible_label(action):
    api = Mock()
    api.comments.return_value = []
    saved = opted_in()
    # Closed issues and open PRs do not count toward the three-issue cap.
    api.request.side_effect = [
        saved,
        [],
        [issue(), issue(), issue(state="closed"), {**issue(), "pull_request": {}}],
        saved,
        issue(alice),
    ]
    event = {
        "action": action,
        "label": {"name": "help wanted"},
        "issue": {"number": 42},
    }
    MODULE["run"](api, "issues", "issues", event, datetime(2026, 1, 2, tzinfo=UTC))
    if action == "unassigned":
        api.request.assert_not_called()
        api.comment.assert_not_called()
        return
    assert api.request.call_args.args == (
        "issues/42/assignees",
        "POST",
        {"assignees": ["Alice"]},
    )
    assert api.comment.call_args.args[:2] == (
        42,
        "@Alice, issue #42 is assigned to you.",
    )


@pytest.mark.parametrize(
    "blocked",
    [
        "unchecked",
        "assigned",
        "ineligible",
        "bot",
        "cap",
        "changed",
        "unconfirmed",
        "notified",
        "released",
    ],
)
def test_interest_assignment_guards(blocked):
    api = Mock()
    api.comments.return_value = []
    saved = opted_in()
    if blocked == "unchecked":
        saved["body"] = saved["body"].replace("[X]", "[ ]")
    elif blocked == "assigned":
        saved["assignees"] = [bob]
    elif blocked == "ineligible":
        saved["labels"] = [{"name": "bug"}]
    elif blocked == "bot":
        saved["user"] = {"login": "bot", "type": "Bot"}
    elif blocked == "notified":
        api.comments.return_value = [
            {
                "user": {"login": "github-actions[bot]"},
                "body": "<!-- failmatrix:issue-author-assignment -->",
            }
        ]
    latest = {**saved, "assignees": [bob]} if blocked == "changed" else saved
    timeline = (
        [
            {
                "event": "unassigned",
                "assignee": alice,
                "created_at": "2026-01-02T00:00:00Z",
            }
        ]
        if blocked == "released"
        else []
    )
    api.request.side_effect = [
        saved,
        timeline,
        [issue()] * 3 if blocked == "cap" else [],
        latest,
        issue(),
    ]
    MODULE["assign_issue_author"](api, 42)
    writes = [call for call in api.request.call_args_list if len(call.args) > 1]
    assert len(writes) == (blocked == "unconfirmed")
    api.comment.assert_not_called()


def pull(number, body, user=alice, sha="a" * 40):
    return {
        "number": number,
        "body": body,
        "user": user,
        "head": {"sha": sha},
        "author_association": "CONTRIBUTOR",
        "state": "open",
        "base": {"ref": "main"},
    }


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
    ("body", "linked", "message"),
    [
        ("<!-- Fixes #NUMBER -->", None, "Link a valid issue"),
        ("Fixes other/repo#7", None, "belongs to another repository"),
        ("Fixes #7", issue(state="closed"), "not an open issue"),
        ("Fixes #7", {**issue(), "pull_request": {}}, "not an open issue"),
        (
            "Fixes #7",
            issue(),
            "Ask a maintainer to assign you to issue [#7](https://github.com/owner/repo/issues/7)",
        ),
        (
            "Fixes #7",
            issue(bob),
            "Issue [#7](https://github.com/owner/repo/issues/7) is assigned to @Bob",
        ),
        ("Fixes #7", issue(alice), None),
        ("Fixes #7\nFixes #8", issue(), None),
        ("See #7 for context", issue(), None),
    ],
)
def test_warning_requires_a_confirmed_reason(body, linked, message):
    candidate = pull(42, body)
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = lambda path, *args: (
        candidate if path == "pulls/42" else linked
    )
    result = MODULE["evaluate"](api, [candidate])[42]
    MODULE["warn_ineligible"](api, candidate, result)
    assert not any(len(call.args) > 1 for call in api.request.call_args_list)
    if message:
        comment = api.comment.call_args.args[1]
        assert "Contributor eligibility warning" in comment
        assert message in comment
        if linked == issue(bob):
            assert "14 days" in comment and "open linked PR" in comment
            assert "Recent contributor activity" in comment
    else:
        api.comment.assert_not_called()


def test_duplicate_warning_is_rechecked_and_deduplicated():
    earlier, candidate = pull(41, "Fixes #7"), pull(42, "Fixes #7")
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = lambda path, *args: {
        "pulls/41": earlier,
        "pulls/42": candidate,
        "issues/7": issue(alice),
    }[path]
    result = MODULE["evaluate"](api, [earlier, candidate])[42]
    MODULE["warn_ineligible"](api, candidate, result)
    assert "PR #41 is already addressing #7" in api.comment.call_args.args[1]
    assert not any(len(call.args) > 1 for call in api.request.call_args_list)
    api.comments.return_value = [
        {
            "user": {"login": "github-actions[bot]"},
            "body": api.comment.call_args.args[2],
        }
    ]
    api.request.reset_mock()
    MODULE["warn_ineligible"](api, candidate, result)
    api.comment.assert_called_once()
    api.request.assert_not_called()


@pytest.mark.parametrize("change", ["error", "exception", "assigned", "comment-failed"])
def test_warning_stops_when_fresh_verification_or_comments_fail(change):
    api = Mock(repo="owner/repo")
    candidate = pull(42, "Fixes #7")
    api.comments.return_value = []
    api.request.side_effect = lambda path, *args: (
        candidate if path == "pulls/42" else issue()
    )
    result = MODULE["evaluate"](api, [candidate])[42]

    if change == "error":
        api.request.side_effect = RuntimeError("temporary failure")
    elif change == "exception":
        api.comments.return_value = [
            {
                "body": "/eligibility-exception Approved",
                "user": {"type": "User", "login": "owner"},
            }
        ]
    elif change == "assigned":
        api.request.side_effect = lambda path, *args: (
            candidate if path == "pulls/42" else issue(alice)
        )
    else:
        api.comment.side_effect = RuntimeError("comment could not be posted")

    MODULE["warn_ineligible"](api, candidate, result)
    assert not any(len(call.args) > 1 for call in api.request.call_args_list)
    if change == "comment-failed":
        api.comment.assert_called_once()
    else:
        api.comment.assert_not_called()


def test_api_failure_skips_warning_and_never_closes_prs():
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = RuntimeError("404 or temporary API failure")
    candidate = pull(42, "Fixes #7")
    result = MODULE["evaluate"](api, [candidate])[42]
    assert not result.passed and result.warning is None
    MODULE["warn_ineligible"](api, candidate, result)
    api.comment.assert_not_called()
    assert not any(len(call.args) > 1 for call in api.request.call_args_list)


@pytest.mark.parametrize(
    ("event_name", "action", "resolved"),
    [
        ("pull_request_target", "reopened", False),
        ("pull_request_target", "reopened", True),
        ("issues", "unassigned", False),
        ("push", None, False),
    ],
)
def test_events_warn_open_ineligible_prs_without_closing(event_name, action, resolved):
    candidate, unrelated = pull(42, "Fixes #7"), pull(43, "Fixes #8", sha="b" * 40)
    api = Mock(repo="owner/repo")
    api.comments.return_value = []
    api.request.side_effect = lambda path, *args, **kwargs: {
        "pulls?state=open&per_page=100": [candidate, unrelated],
        "pulls/42": candidate,
        "pulls/43": unrelated,
        "issues/7": issue(alice) if resolved else issue(),
        "issues/8": issue(),
    }[path]
    event = {"action": action, "issue": {"number": 7}, "pull_request": candidate}
    MODULE["run"](
        api, "eligibility", event_name, event, datetime(2026, 1, 30, tzinfo=UTC)
    )
    assert not any("PATCH" in call.args for call in api.request.call_args_list)
    warned = [call.args[0] for call in api.comment.call_args_list]
    expected = [43] if resolved else [42, 43]
    assert warned == expected
    if not resolved:
        assert (
            "[#7](https://github.com/owner/repo/issues/7)"
            in api.comment.call_args_list[0].args[1]
        )
        # Re-running the same event must not duplicate existing warning comments.
        markers = {
            call.args[0]: [
                {
                    "user": {"login": "github-actions[bot]"},
                    "body": call.args[2],
                }
            ]
            for call in api.comment.call_args_list
        }
        api.comments.side_effect = lambda num: markers.get(num, [])
        api.comment.reset_mock()
        MODULE["run"](
            api, "eligibility", event_name, event, datetime(2026, 1, 30, tzinfo=UTC)
        )
        api.comment.assert_not_called()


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


def test_eligibility_warnings_stop_after_assignment_without_posting_statuses():
    api = Mock(repo="owner/repo")
    candidate = {
        **pull(42, "Fixes #7"),
        "base": {"ref": "main"},
        "merge_commit_sha": "b" * 40,
    }
    saved = {}

    def request(path, method="GET", body=None, **kwargs):
        assert method == "GET"
        assert "statuses/" not in path and not path.endswith("/status")
        if path == "pulls?state=open&per_page=100":
            return [candidate]
        if path == "pulls/42":
            return candidate
        assert path == "issues/7"
        return issue(alice) if saved else issue()

    api.comments.return_value = []
    api.request.side_effect = request
    now = datetime(2026, 1, 30, tzinfo=UTC)
    recheck = MODULE["run"]
    recheck(api, "eligibility", "issues", {"action": "unassigned"}, now)
    api.comment.assert_called_once()
    assert (
        "[#7](https://github.com/owner/repo/issues/7)" in api.comment.call_args.args[1]
    )
    api.comment.reset_mock()
    saved["assignment"] = True
    recheck(api, "eligibility", "issues", {"action": "assigned"}, now)
    api.comment.assert_not_called()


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
    assert "statuses" not in jobs["eligibility"]["permissions"]
    assert jobs["eligibility"]["permissions"]["issues"] == "read"
    assert jobs["eligibility"]["permissions"]["pull-requests"] == "write"
    for job in jobs.values():
        checkout = job["steps"][0]
        assert checkout["with"] == {
            "ref": "refs/heads/main",
            "persist-credentials": "false",
        }
        assert all("${{" not in step.get("run", "") for step in job["steps"])
