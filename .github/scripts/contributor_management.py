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

"""Handle trusted contributor workflow events. GitHub content is data."""

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

BOT = "github-actions[bot]"
CONTEXT = "contributor-eligibility"
ELIGIBLE_LABELS = {"good first issue", "help wanted"}
BLOCKED_LABELS = {"duplicate", "invalid", "wontfix", "question", "blocked"}
_LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}")
_REQUEST = re.compile(
    r"(?:please assign (?:this|me)|assign (?:this to )?me|"
    r"(?:can|could|may) i (?:work on|take|claim) (?:this|it))"
    r"(?: issue)?[?.!]?",
    re.IGNORECASE,
)
_ISSUE_REF = re.compile(
    r"^\s{0,3}(?:(?:fix(?:es|ed)?|clos(?:e|es|ed)|resolv(?:e|es|ed))\s+|issue:\s*)"
    r"(?:(https://github\.com/[\w.-]+/[\w.-]+/issues/)|(\b[\w.-]+/[\w.-]+)?#)"
    r"([1-9][0-9]{0,9})\.?\s*$",
    re.IGNORECASE,
)
_SHA = re.compile(r"[0-9a-f]{40}")


class GitHub:
    def __init__(self, repo: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo):
            raise ValueError("Invalid repository")
        self.repo = repo

    def request(
        self,
        path: str,
        method: str = "GET",
        body: dict[str, Any] | None = None,
        *,
        paginate: bool = False,
    ) -> Any:
        endpoint = path if path == "graphql" else f"repos/{self.repo}/{path}"
        args = ["gh", "api", "--method", method, endpoint]
        if paginate:
            args += ["--paginate", "--slurp"]
        if body is not None:
            args += ["--input", "-"]
        result = subprocess.run(
            args,
            input=json.dumps(body) if body is not None else "",
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(
                f"GitHub {method} request failed for {path.split('/')[0]}."
            )
        data = json.loads(result.stdout) if result.stdout else None
        if not paginate:
            return data
        if not isinstance(data, list) or any(
            not isinstance(page, list) for page in data
        ):
            raise RuntimeError("GitHub returned an invalid paginated response.")
        return [item for page in data for item in page]

    def comments(self, number: int) -> list[dict[str, Any]]:
        return self.request(f"issues/{number}/comments?per_page=100", paginate=True)

    def comment(self, number: int, text: str, marker: str) -> None:
        self.request(
            f"issues/{number}/comments", "POST", {"body": f"{text}\n\n{marker}"}
        )

    def linked_prs(self, issue: int) -> dict[str, Any]:
        owner_name, name = self.repo.split("/")
        result = self.request(
            "graphql",
            "POST",
            {
                "query": """
                    query($owner:String!, $name:String!, $issue:Int!) {
                      repository(owner:$owner, name:$name) {
                        issue(number:$issue) {
                          closedByPullRequestsReferences(
                            first:100, includeClosedPrs:true
                          ) {
                            nodes { state updatedAt }
                            pageInfo { hasNextPage }
                          }
                        }
                      }
                    }
                """,
                "variables": {"owner": owner_name, "name": name, "issue": issue},
            },
        )
        if result.get("errors"):
            raise RuntimeError("Could not verify linked pull requests.")
        data = result["data"]["repository"]["issue"]
        if data is None:
            raise RuntimeError("Could not verify linked pull requests.")
        return data["closedByPullRequestsReferences"]


def human(user: dict[str, Any]) -> str | None:
    login = user.get("login", "")
    return login if user.get("type") == "User" and _LOGIN.fullmatch(login) else None


def bot_marker(comments: list[dict[str, Any]], marker: str) -> dict[str, Any] | None:
    return next(
        (c for c in comments if c["user"]["login"] == BOT and marker in c["body"]),
        None,
    )


def eligible(issue: dict[str, Any]) -> bool:
    labels = {label["name"].casefold() for label in issue["labels"]}
    return (
        "pull_request" not in issue
        and issue["state"] == "open"
        and bool(labels & ELIGIBLE_LABELS)
        and not labels & BLOCKED_LABELS
    )


def assignees(data: dict[str, Any]) -> set[str]:
    return {user["login"].casefold() for user in data["assignees"]}


def assignment_changed(api: GitHub, number: int, login: str, since: str) -> bool:
    events = api.request(f"issues/{number}/timeline?per_page=100", paginate=True)
    return any(
        event.get("event") in {"assigned", "unassigned"}
        and (event.get("assignee") or {}).get("login", "").casefold() == login
        and moment(event["created_at"]) >= moment(since)
        for event in events
    )


def assignment(api: GitHub, number: int, comment: dict[str, Any]) -> bool:
    author = human(comment["user"])
    command = comment["body"].strip().casefold()
    if not author or (
        command not in {"/assign", "/unassign"} and not _REQUEST.fullmatch(command)
    ):
        return False

    marker = f"<!-- failmatrix:assignment-command:{int(comment['id'])} -->"
    comments = api.comments(number)
    if bot_marker(comments, marker):
        return False

    issue = api.request(f"issues/{number}")
    current = assignees(issue)
    if "pull_request" in issue or issue.get("locked"):
        return False
    if command == "/assign":
        if current == {author.casefold()}:
            response = "You already have this assignment."
        elif not eligible(issue):
            response = (
                "Choose an open issue labeled `good first issue` or `help wanted`."
            )
        elif current:
            response = (
                "This issue is already assigned. Choose another unassigned issue."
            )
        elif assignment_changed(api, number, author.casefold(), comment["created_at"]):
            response = (
                "Your assignment changed after this comment. Post a fresh command."
            )
        else:
            updated = api.request(
                f"issues/{number}/assignees", "POST", {"assignees": [author]}
            )
            response = (
                f"Assigned to you. Put `Fixes #{number}` in your PR."
                if author.casefold() in assignees(updated)
                else "GitHub could not assign you. Ask a maintainer to help."
            )
    elif command == "/unassign":
        if author.casefold() not in current:
            response = "You can only release your own assignment."
        elif assignment_changed(api, number, author.casefold(), comment["created_at"]):
            response = (
                "Your assignment changed after this comment. Post a fresh command."
            )
        else:
            updated = api.request(
                f"issues/{number}/assignees", "DELETE", {"assignees": [author]}
            )
            response = (
                "Your assignment has been released."
                if author.casefold() not in assignees(updated)
                else "Could not release the assignment. Ask a maintainer to help."
            )
    else:
        hint = f"<!-- failmatrix:assignment-hint:{author.casefold()} -->"
        if bot_marker(comments, hint):
            return False
        response = (
            f"Use `/assign` in its own comment to claim an eligible issue.\n\n{hint}"
        )

    api.comment(number, response, marker)
    return True


def issue_links(body: str | None) -> set[tuple[str | None, int]]:
    """Read explicit references outside Markdown fences and comments."""
    refs = set()
    fence = ""
    clean = re.sub(r"<!--[^\0]*?(?:-->|\Z)", "", body or "")
    for line in clean.splitlines():
        if match := re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line):
            token, trailing = match.groups()
            if not fence:
                fence = token
            elif token.startswith(fence) and not trailing.strip():
                fence = ""
            continue
        if not fence and (match := _ISSUE_REF.match(line)):
            url, slug, number = match.groups()
            target = (
                url.casefold()
                .removeprefix("https://github.com/")
                .removesuffix("/issues/")
                if url
                else slug
            )
            refs.add((target.casefold() if target else None, int(number)))
    return refs


def issue_references(body: str | None, repo: str) -> set[int]:
    return {
        number
        for target, number in issue_links(body)
        if target in {None, repo.casefold()}
    }


def owner(api: GitHub, user: dict[str, Any]) -> bool:
    login = human(user)
    return bool(login and login.casefold() == api.repo.split("/", 1)[0].casefold())


def exception(api: GitHub, number: int) -> bool:
    for comment in reversed(api.comments(number)):
        text = comment["body"].strip()
        if text != "/eligibility-normal" and not re.fullmatch(
            r"/eligibility-exception\s+\S[^\r\n]*", text
        ):
            continue
        actor = human(comment["user"])
        if not actor:
            continue
        if not owner(api, comment["user"]):
            if comment.get("author_association") not in {
                "OWNER",
                "MEMBER",
                "COLLABORATOR",
            }:
                continue
            role = api.request(f"collaborators/{actor}/permission")["role_name"]
            if role not in {"admin", "maintain"}:
                continue
        return text != "/eligibility-normal"
    return False


class Decision(NamedTuple):
    passed: bool
    reason: str
    closure: str | None = None
    duplicate: int | None = None


def evaluate(api: GitHub, pulls: list[dict[str, Any]]) -> dict[int, Decision]:
    outcomes: dict[int, Decision] = {}
    claimed: dict[int, int] = {}
    issues: dict[int, dict[str, Any]] = {}
    for pull in sorted(pulls, key=lambda item: item["number"]):
        number = pull["number"]
        user = pull["user"]
        links = issue_links(pull["body"])
        refs = {ref for target, ref in links if target in {None, api.repo.casefold()}}
        unambiguous = len(links) == 1
        if owner(api, user) or (user["type"], user["login"]) == (
            "Bot",
            "dependabot[bot]",
        ):
            outcomes[number] = Decision(True, "Repository owner or Dependabot.")
            for ref in refs:
                claimed.setdefault(ref, number)
            continue
        try:
            if exception(api, number):
                outcomes[number] = Decision(
                    True, "Maintainer exception recorded in this PR."
                )
                for ref in refs:
                    claimed.setdefault(ref, number)
                continue
            if len(refs) != 1:
                reason = "Add one same-repository issue using Fixes #NUMBER."
                missing = not links and not re.search(
                    r"#\s*\d|/issues/|\b(?:fixes|closes|resolves|issue:)\s*#",
                    re.sub(r"<!--[^\0]*?(?:-->|\Z)", "", pull["body"] or ""),
                    re.IGNORECASE,
                )
                outcomes[number] = Decision(
                    False,
                    reason,
                    reason
                    if missing
                    else f"The referenced issue belongs to another repository. {reason}"
                    if not refs and unambiguous
                    else None,
                )
                continue
            ref = next(iter(refs))
            if ref not in issues:
                issues[ref] = api.request(f"issues/{ref}")
            issue = issues[ref]
            if issue["state"] != "open" or "pull_request" in issue:
                reason = f"#{ref} is not an open issue."
                outcomes[number] = Decision(
                    False,
                    reason,
                    f"{reason} Link an open issue assigned to you."
                    if unambiguous
                    else None,
                )
            elif not human(user) or user["login"].casefold() not in assignees(issue):
                current = [human(assignee) for assignee in issue["assignees"]]
                closure = None
                if not current:
                    closure = (
                        f"Issue #{ref} is unassigned. Comment `/assign` on #{ref} "
                        "and wait for confirmation before opening or reopening your PR."
                    )
                elif all(current):
                    names = ", ".join(
                        f"@{login}" for login in sorted(filter(None, current))
                    )
                    closure = (
                        f"Issue #{ref} is assigned to {names}. Ask a maintainer before "
                        "taking over. The bot may release self-assignments after "
                        "14 days of inactivity and at least one day of notice. Recent "
                        "contributor activity or an open linked PR keeps it active."
                    )
                outcomes[number] = Decision(
                    False,
                    f"Ask to be assigned to #{ref} or comment /assign there.",
                    closure if unambiguous else None,
                )
            elif ref in claimed:
                reason = f"PR #{claimed[ref]} is already addressing #{ref}."
                outcomes[number] = Decision(
                    False,
                    reason,
                    f"{reason} Please coordinate there." if unambiguous else None,
                    claimed[ref],
                )
            else:
                claimed[ref] = number
                outcomes[number] = Decision(
                    True, f"Author is assigned to open issue #{ref}."
                )
        except (RuntimeError, subprocess.TimeoutExpired):
            outcomes[number] = Decision(
                False,
                "Could not verify issue or access. Ask a maintainer to recheck.",
            )
    return outcomes


def open_pulls(api: GitHub) -> list[dict[str, Any]]:
    return api.request("pulls?state=open&per_page=100", paginate=True)


def external(pull: dict[str, Any]) -> bool:
    return bool(human(pull["user"])) and pull.get("author_association") in {
        "NONE",
        "FIRST_TIMER",
        "FIRST_TIME_CONTRIBUTOR",
        "CONTRIBUTOR",
    }


def close_ineligible(api: GitHub, pull: dict[str, Any], decision: Decision) -> None:
    if not decision.closure or not external(pull):
        return
    number = pull["number"]
    endpoint = f"pulls/{number}"

    def confirmed() -> bool:
        latest = api.request(endpoint)
        if (
            not external(latest)
            or latest["state"] != "open"
            or latest.get("locked")
            or latest["base"]["ref"] != "main"
            or latest["head"]["sha"] != pull["head"]["sha"]
            or latest["body"] != pull["body"]
        ):
            return False
        candidates = [latest]
        if decision.duplicate is not None:
            earlier = api.request(f"pulls/{decision.duplicate}")
            if earlier["state"] != "open" or earlier["base"]["ref"] != "main":
                return False
            candidates.append(earlier)
        return evaluate(api, candidates)[number] == decision

    # The workflow serializes bot events. Recheck after announcing, in case a
    # contributor or maintainer edited the PR or issue during the run.
    digest = hashlib.sha256(decision.closure.encode()).hexdigest()
    marker = f"<!-- failmatrix:eligibility-closure:{digest} -->"
    try:
        if not confirmed():
            return
        if not bot_marker(api.comments(number), marker):
            api.comment(
                number,
                "This PR is currently ineligible and may be closed. "
                f"{decision.closure}\n\n"
                "Once the eligibility problem is resolved, reopen this PR. "
                "Ask a maintainer if you need an exception.",
                marker,
            )
        if confirmed():
            api.request(endpoint, "PATCH", {"state": "closed"})
    except (RuntimeError, subprocess.TimeoutExpired):
        print(f"PR #{number}: Could not complete the verified closure.")


def eligibility_statuses(
    pulls: list[dict[str, Any]], outcomes: dict[int, Decision]
) -> dict[str, tuple[bool, str]]:
    # A status is scoped to a commit. An eligible sibling must not hide a failing PR.
    statuses: dict[str, tuple[bool, str]] = {}
    for pull in sorted(pulls, key=lambda item: item["number"]):
        number = pull["number"]
        decision = outcomes[number]
        for sha in (pull["head"]["sha"], pull.get("merge_commit_sha")):
            if sha and _SHA.fullmatch(sha) and statuses.get(sha, (True, ""))[0]:
                statuses[sha] = decision.passed, f"PR #{number}: {decision.reason}"
    return statuses


def moment(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def inactivity(
    api: GitHub, issue: dict[str, Any], open_refs: set[int], now: datetime
) -> bool:
    number = issue["number"]
    if (
        not eligible(issue)
        or issue.get("locked")
        or number in open_refs
        or len(issue["assignees"]) != 1
    ):
        return False
    author = human(issue["assignees"][0])
    if not author:
        return False
    login = author.casefold()
    events = api.request(f"issues/{number}/timeline?per_page=100", paginate=True)
    last_claim = next(
        (
            event
            for event in reversed(events)
            if event.get("event") in {"assigned", "unassigned"}
            and (event.get("assignee") or {}).get("login", "").casefold() == login
        ),
        None,
    )
    # Native maintainer assignments never enter the automated inactivity lifecycle.
    if (
        not last_claim
        or last_claim["event"] != "assigned"
        or (last_claim.get("actor") or {}).get("login") != BOT
    ):
        return False
    active = moment(last_claim["created_at"])
    for event in events:
        source = (event.get("source") or {}).get("issue") or {}
        if "pull_request" in source:
            if source["state"] == "open":
                return False
            active = max(active, moment(source["updated_at"]))
        if (event.get("actor") or {}).get("login", "").casefold() == login:
            active = max(active, moment(event["created_at"]))
    if now - active < timedelta(days=7):
        return False
    linked = api.linked_prs(number)
    if linked["pageInfo"]["hasNextPage"] or any(
        pr is None or pr["state"] == "OPEN" for pr in linked["nodes"]
    ):
        return False
    for pr in linked["nodes"]:
        active = max(active, moment(pr["updatedAt"]))
    if now - active < timedelta(days=7):
        return False

    marker = f"<!-- failmatrix:assignment-reminder:{int(last_claim['id'])} -->"
    reminder = bot_marker(api.comments(number), marker)
    if not reminder:
        api.comment(
            number,
            f"@{author}, are you still working on this? An update or linked PR keeps "
            "the assignment active. We may release it after 14 days of inactivity.",
            marker,
        )
        return False
    if now - active < timedelta(days=14) or now - moment(
        reminder["created_at"]
    ) < timedelta(days=1):
        return False
    latest = api.request(f"issues/{number}")
    if assignees(latest) != {login} or not eligible(latest) or latest.get("locked"):
        return False
    # Recheck links and timeline before acting on aged evidence.
    if (
        api.request(f"issues/{number}/timeline?per_page=100", paginate=True) != events
        or api.linked_prs(number) != linked
        or any(
            number in issue_references(pr["body"], api.repo) for pr in open_pulls(api)
        )
    ):
        return False
    updated = api.request(
        f"issues/{number}/assignees", "DELETE", {"assignees": [author]}
    )
    if login in assignees(updated):
        return False
    api.comment(
        number,
        "Released the inactive assignment. The issue is available again.",
        f"<!-- failmatrix:assignment-release:{int(last_claim['id'])} -->",
    )
    return True


def publish(api: GitHub, statuses: dict[str, tuple[bool, str]], now: datetime) -> None:
    errors = 0
    for sha, (passed, description) in sorted(
        statuses.items(), key=lambda item: item[1]
    ):
        state = "success" if passed else "failure"
        description = description[:140]
        try:
            prior = api.request(f"commits/{sha}/status")["statuses"]
            latest = next((item for item in prior if item["context"] == CONTEXT), None)
            if (
                latest
                and (latest.get("creator") or {}).get("login") == BOT
                and latest["state"] == state
                and latest["description"] == description
                and now - moment(latest["created_at"]) < timedelta(days=1)
            ):
                continue
            api.request(
                f"statuses/{sha}",
                "POST",
                {
                    "state": state,
                    "context": CONTEXT,
                    "description": description,
                    "target_url": f"https://github.com/{api.repo}/blob/main/CONTRIBUTING.md",
                },
            )
        except (RuntimeError, subprocess.TimeoutExpired):
            errors += 1
    if errors:
        raise RuntimeError("Some eligibility statuses could not be published.")


def run(
    api: GitHub, mode: str, event_name: str, event: dict[str, Any], now: datetime
) -> None:
    if mode == "issues":
        if event_name == "issue_comment":
            item = event["issue"]
            if event["action"] == "created" and "pull_request" not in item:
                assignment(api, item["number"], event["comment"])
        elif event_name in {"schedule", "workflow_dispatch"}:
            pr_refs = {
                ref
                for pr in open_pulls(api)
                for ref in issue_references(pr["body"], api.repo)
            }
            candidates = api.request("issues?state=open&per_page=100", paginate=True)
            failed = 0
            for item in candidates:
                try:
                    inactivity(api, item, pr_refs, now)
                except (RuntimeError, subprocess.TimeoutExpired):
                    failed += 1
            if failed:
                raise RuntimeError(
                    f"Inactivity could not be verified for {failed} issue(s)."
                )
        return
    if event_name == "issue_comment":
        comment = event["comment"]
        if not human(comment["user"]):
            return
        if "pull_request" in event["issue"]:
            old = event.get("changes", {}).get("body", {}).get("from", "")
            if not any(
                body.strip().startswith(
                    ("/eligibility-exception", "/eligibility-normal")
                )
                for body in (comment["body"], old)
            ):
                return
        elif comment["body"].strip().casefold() not in {"/assign", "/unassign"}:
            return
    pulls = [pr for pr in open_pulls(api) if pr["base"]["ref"] == "main"]
    outcomes = evaluate(api, pulls)
    publish(api, eligibility_statuses(pulls, outcomes), now)
    pr_number = None
    issue_number = None
    if event_name == "pull_request_target" and event.get("action") != "closed":
        pr_number = event["pull_request"]["number"]
    elif event_name in {"issue_comment", "issues"}:
        item = event.get("issue", {})
        if "pull_request" in item:
            pr_number = item["number"]
        elif event_name == "issues" or event.get("action") == "created":
            issue_number = item.get("number")
    for pr in pulls:
        if pr["number"] == pr_number or (
            issue_number is not None
            and issue_number in issue_references(pr["body"], api.repo)
        ):
            close_ineligible(api, pr, outcomes[pr["number"]])


def main() -> None:
    api = GitHub(os.environ["GITHUB_REPOSITORY"])
    event = json.loads(
        Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")
    )
    mode = sys.argv[1]
    if mode not in {"issues", "eligibility"}:
        raise ValueError("Invalid contributor-management mode.")
    run(api, mode, os.environ["GITHUB_EVENT_NAME"], event, datetime.now(UTC))


if __name__ == "__main__":
    main()
