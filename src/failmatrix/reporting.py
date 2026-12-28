"""Build and render a local report from collected evidence."""

import re
from collections import Counter
from dataclasses import asdict
from html import escape
from typing import Any

from failmatrix.attribution import Attribution
from failmatrix.classification import Classification
from failmatrix.github import FAILED, Evidence
from failmatrix.grouping import Grouping, JobKey
from failmatrix.security import Redactor, github_source_url

Report = dict[str, Any]

_NEXT_STEPS = {
    "suspected PR regression": "Reproduce the job and inspect related PR changes.",
    "observed pre-existing failure": "Review the linked base failure for context.",
    "possible flaky behavior": "Compare linked attempts and their logs.",
    "inconclusive": "Verify workflow compatibility and collect accessible logs.",
}
_ASSERTION = re.compile(
    r"\bAssertionError\b|assertion (?:failed|error)|^assert\s", re.IGNORECASE
)
_TEST_ASSERTION_STEP = (
    "Open the failed test and source frame to reproduce the assertion locally."
)
_TEST_LOG_STEP = (
    "Inspect the failed test output in the linked job log for failure or abort details."
)
_CATEGORY_STEPS = {
    "repository_policy": "Check the PR against the reported repository rule.",
    "performance": "Repeat the benchmark on the same runner and check the threshold.",
}


def _has_trace_or_assertion(
    stack_trace: Any, exception_type: str | None, message: str | None
) -> bool:
    if stack_trace:
        return True
    if exception_type and "AssertionError" in exception_type:
        return True
    return bool(message and _ASSERTION.search(message))


def _category_step(category: str | None, *, has_trace_or_assertion: bool) -> str | None:
    if category == "test":
        return _TEST_ASSERTION_STEP if has_trace_or_assertion else _TEST_LOG_STEP
    return _CATEGORY_STEPS.get(category or "")


def build_report(
    evidence: Evidence,
    grouping: Grouping,
    classifications: dict[JobKey, Classification],
    attribution: Attribution,
    redactor: Redactor,
) -> Report:
    payload = asdict(evidence)
    payload["grouping"] = asdict(grouping)
    payload["attribution"] = asdict(attribution)
    log_counts: Counter[str] = Counter()
    attempts = failed_attempts = 0
    jobs = failed_runs_without_checks = 0
    workflow_failures = []
    for run in payload["runs"]:
        latest = run["metadata"].get("run_attempt", 1)
        latest_has_failed_check = False
        attempts += len(run["attempts"])
        for attempt in run["attempts"]:
            jobs += len(attempt["jobs"])
            outcome = attempt["metadata"].get("conclusion")
            if outcome in FAILED:
                failed_attempts += 1
            if not attempt["jobs"] and outcome in FAILED:
                run_id = run["metadata"]["id"]
                number = attempt["number"]
                root = f"https://github.com/{evidence.target.repository}/actions/runs"
                workflow_failures.append(
                    {
                        "run_id": run_id,
                        "attempt": number,
                        "conclusion": outcome,
                        "url": f"{root}/{run_id}/attempts/{number}",
                    }
                )
            for job in attempt["jobs"]:
                key = (run["metadata"]["id"], attempt["number"], job["metadata"]["id"])
                result = classifications.get(key)
                if result is not None:
                    if attempt["number"] == latest:
                        latest_has_failed_check = True
                    job["classification"] = asdict(result)
                    log_counts[result.evidence_status] += 1
        if run["metadata"].get("conclusion") in FAILED and not latest_has_failed_check:
            failed_runs_without_checks += 1
    verdicts = payload["attribution"]["verdicts"]
    group_advice = {}
    for group in grouping.groups:
        has_trace = group.category == "test" and any(
            _has_trace_or_assertion(
                result.stack_trace, result.exception_type, result.message
            )
            for occ in group.occurrences
            if (result := classifications.get((occ.run_id, occ.attempt, occ.job_id)))
            is not None
        )
        group_advice[group.group_id] = _category_step(
            group.category, has_trace_or_assertion=has_trace
        )
    for verdict in verdicts:
        verdict["recommended_next_step"] = _NEXT_STEPS[verdict["verdict"]]
        if verdict["verdict"] == "inconclusive" and attribution.base_sha is None:
            verdict["recommended_next_step"] = (
                "Use the PR URL, if known, to find comparable base-revision results."
            )
        advice = group_advice.get(verdict["group_id"])
        if advice and verdict["verdict"] in {"inconclusive", "suspected PR regression"}:
            verdict["recommended_next_step"] += " " + advice

    failed_runs = sum(run.metadata.get("conclusion") in FAILED for run in evidence.runs)
    incomplete = (
        bool(evidence.notes)
        or not evidence.runs
        or not jobs
        or bool(failed_runs_without_checks)
        or any(run.metadata.get("status") != "completed" for run in evidence.runs)
        or any(status != "downloaded" for status in log_counts)
        or bool(grouping.ungrouped)
        or any(item["verdict"] == "inconclusive" for item in verdicts)
    )
    next_steps = []
    if any(item["conclusion"] == "action_required" for item in workflow_failures):
        next_steps.append(
            "Open the affected Actions runs to check for approval or policy blocks."
        )
    if any(log_counts.get(status) for status in ("unavailable", "not_requested")):
        next_steps.append(
            "Check Actions read access and whether GitHub still retains the logs."
        )
    if any(
        log_counts.get(status) for status in ("truncated", "timed_out", "interrupted")
    ):
        next_steps.append(
            "Open the failed step in GitHub to see the remaining log evidence."
        )
    if log_counts.get("budget_exhausted"):
        next_steps.append(
            "Use a specific workflow attempt URL to narrow log collection."
        )
    if incomplete and not next_steps and evidence.notes:
        next_steps.append(
            "Review collection notes for missing workflow or job evidence."
        )
    if not evidence.runs:
        next_steps.append(
            "Check the PR workflow status or supply a specific Actions run URL."
        )
    payload["summary"] = {
        "run_count": len(evidence.runs),
        "attempt_count": attempts,
        "job_count": jobs,
        "failed_check_count": len(classifications),
        "failed_attempt_count": failed_attempts,
        "failed_run_count": failed_runs,
        "failed_runs_without_checks": failed_runs_without_checks,
        "workflow_failures_without_jobs": workflow_failures,
        "unique_failure_count": grouping.unique_failure_count,
        "ungrouped_occurrence_count": grouping.ungrouped_occurrence_count,
        "log_status_counts": dict(sorted(log_counts.items())),
        "analysis_status": "incomplete"
        if incomplete
        else "complete_for_collected_runs",
        "recommended_next_steps": next_steps,
    }
    # asdict copied the input lists. Replace their contents one item at a
    # time so the raw and sanitized job trees don't have to coexist.
    return redactor.data(payload, reuse_lists=True)


def _inline(value: object, *, markdown: bool) -> str:
    text = " ".join(str(value).split())
    if not markdown:
        return text
    return re.sub(r"([\\\x60*_{}\[\]()!#:|~])", r"\\\1", escape(text, quote=False))


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def render_text(report: Report, *, markdown: bool = False) -> str:
    """Render human-readable terminal or safely escaped Markdown output."""
    summary = report["summary"]

    def inline(value: object) -> str:
        return _inline(value, markdown=markdown)

    def source(label: str, value: str | None) -> str:
        url = github_source_url(value or "")
        if not url:
            return label
        return f"[{label}]({url})" if markdown else f"{label} {url}"

    lines = ["# FailMatrix CI report" if markdown else "FailMatrix CI report", ""]
    pr = report["pull_request"]
    if pr:
        lines.append(
            f"PR {inline('#' + str(pr['number']))}  "
            f"head {inline(pr['head']['sha'])}  base {inline(pr['base']['sha'])}"
        )
    lines.extend(
        [
            f"Collected {_counted(summary['run_count'], 'run')}, "
            f"{_counted(summary['attempt_count'], 'attempt')}, "
            f"{_counted(summary['job_count'], 'job')}.",
            "Failed checks observed: "
            f"{_counted(summary['failed_check_count'], 'job attempt')}.",
            f"Failed workflow attempts: {summary['failed_attempt_count']} "
            f"of {summary['attempt_count']} collected.",
            f"Runs whose latest attempt failed: {summary['failed_run_count']} "
            f"of {summary['run_count']}.",
        ]
    )
    if summary["analysis_status"] == "incomplete":
        lines.append("Analysis incomplete. Counts cover collected evidence only.")
    if summary["failed_runs_without_checks"]:
        count = summary["failed_runs_without_checks"]
        lines.append(f"Latest run failures without recorded failed checks: {count}.")
    for item in summary["workflow_failures_without_jobs"]:
        label = f"Workflow run {item['run_id']} attempt {item['attempt']}"
        conclusion = inline(item["conclusion"].replace("_", " "))
        lines.append(f"- {source(label, item['url'])}: {conclusion}. No jobs listed.")
    for status, count in summary["log_status_counts"].items():
        lines.append(f"Logs {inline(status.replace('_', ' '))}: {count}")

    grouping = report["grouping"]
    unique_failures = _counted(
        grouping["unique_failure_count"], "unique supported failure"
    )
    lines.extend(
        [
            "",
            "Failure grouping: "
            f"{_counted(grouping['occurrence_count'], 'occurrence')}, "
            f"{unique_failures}, "
            f"{grouping['ungrouped_occurrence_count']} ungrouped.",
        ]
    )
    verdicts = {item["group_id"]: item for item in report["attribution"]["verdicts"]}
    for group in grouping["groups"]:
        heading = (
            f"{group['group_id']}  {group['category']}  "
            f"{_counted(group['occurrence_count'], 'occurrence')}"
        )
        lines.extend(["", f"## {heading}" if markdown else heading, ""])
        verdict = verdicts.get(group["group_id"])
        if verdict:
            lines.extend([f"Attribution: {inline(verdict['verdict'])}", ""])
            lines.extend(f"- {inline(reason)}" for reason in verdict["reasons"])
        for job in group["occurrences"]:
            lines.append(_occurrence_text(job, inline, source, markdown=markdown))
        if verdict:
            for label, refs in (
                ("Baseline", verdict["baselines"]),
                ("PR rerun", verdict["pr_reruns"]),
            ):
                for ref in refs:
                    relation = inline(ref["relation"].replace("_", " "))
                    line = f"- {source(label, ref['url'])} · {relation}"
                    if ref["excerpt"]:
                        line += f" · {inline(ref['excerpt'])}"
                    lines.append(line)
            recommendation = inline(verdict["recommended_next_step"])
            lines.extend(["", f"Next step: {recommendation}"])

    if grouping["ungrouped"]:
        job_classifications: dict[JobKey, dict[str, Any]] = {}
        if any(
            item["occurrence"]["category"] == "test" for item in grouping["ungrouped"]
        ):
            for run in report.get("runs") or ():
                run_id = run["metadata"]["id"]
                for attempt in run.get("attempts") or ():
                    number = attempt["number"]
                    for job in attempt.get("jobs") or ():
                        result = job.get("classification")
                        if result is not None:
                            job_classifications[
                                (run_id, number, job["metadata"]["id"])
                            ] = result
        lines.extend(
            ["", "## Ungrouped checks" if markdown else "Ungrouped checks", ""]
        )
        for item in grouping["ungrouped"]:
            occurrence = item["occurrence"]
            line = _occurrence_text(occurrence, inline, source, markdown=markdown)
            has_trace = False
            if occurrence["category"] == "test":
                key = (
                    occurrence["run_id"],
                    occurrence["attempt"],
                    occurrence["job_id"],
                )
                result = job_classifications.get(key)
                has_trace = (
                    _has_trace_or_assertion(
                        result.get("stack_trace"),
                        result.get("exception_type"),
                        result.get("message"),
                    )
                    if result is not None
                    else _has_trace_or_assertion(
                        (), None, occurrence.get("evidence_excerpt")
                    )
                )
            advice = _category_step(
                occurrence["category"], has_trace_or_assertion=has_trace
            )
            lines.append(
                f"{line} · {inline(item['reason'].replace('_', ' '))}"
                + (f" · {inline(advice)}" if advice else "")
            )
    notes = report["notes"]
    if notes and markdown:
        lines.extend(["", "## Collection notes", ""])
        lines.extend(f"- {inline(note)}" for note in notes)
    for step in summary["recommended_next_steps"]:
        lines.append(f"Next step: {inline(step)}")
    return "\n".join(lines)


def _occurrence_text(job, inline, source, *, markdown: bool) -> str:
    category = inline(job["category"] or "insufficient evidence")
    status = inline(job["evidence_status"])
    label = f"Job {job['job_id']}"
    heading = source(label, job["job_url"]) if markdown else label
    line = f"- {heading}: {category} ({status})"
    if not markdown:
        line += f" · {source('source', job['job_url'])}"
    if job["workflow_name"] or job["job_name"]:
        identity = " / ".join(
            name for name in (job["workflow_name"], job["job_name"]) if name
        )
        line += f" · {inline(identity)}"
    line += f" · {source('attempt ' + str(job['attempt']), job['attempt_url'])}"
    if job["failed_step"]:
        line += f" · step {inline(job['failed_step'])}"
    if job["test_id"]:
        line += f" · test {inline(job['test_id'])}"
    if job["evidence_excerpt"]:
        line += f" · {inline(job['evidence_excerpt'])}"
    return line
