import json
from copy import deepcopy

import pytest
from typer.testing import CliRunner

from failmatrix import cli
from failmatrix.attribution import Attribution, Reference, Verdict
from failmatrix.github import Attempt, Evidence, Job, Run, parse_target
from failmatrix.grouping import group_failures
from failmatrix.reporting import build_report, render_text
from failmatrix.security import Redactor

SHA = "1" * 40
BASE = "2" * 40
URL = "https://github.com/org/repo/actions/runs/10"
TOKEN = "example-opaque-token"


def fixture(monkeypatch, *, flaky=False):
    def collect(self, target):
        metadata = {
            "id": 10,
            "head_sha": SHA,
            "status": "completed",
            "conclusion": "failure",
        }
        good = Job(
            {
                "id": 11,
                "name": "\x1b[31m[click](https://evil.test)\x1b[0m\u202e <img src=x>",
            },
            "downloaded",
            "FAILED tests/test_cart.py::test_item - AssertionError: expected stock",
        )
        attempts = [Attempt(1, metadata, [good])]
        notes = []
        if flaky:
            metadata = {**metadata, "conclusion": "success", "run_attempt": 2}
            passed = Job({"id": 13, "status": "completed", "conclusion": "success"})
            attempts.append(Attempt(2, metadata, [passed]))
        else:
            missing = Job(
                {
                    "id": 12,
                    "html_url": "javascript:alert(1)",
                    "api_key": "unsafe-value",
                },
                "unavailable",
            )
            attempts[0].jobs.append(missing)
            notes.append(f"Job 12 logs unavailable. Protected credential: {TOKEN}")
        return Evidence(
            target,
            {"number": 3, "head": {"sha": SHA}, "base": {"sha": BASE, "ref": "main"}},
            [Run(metadata, attempts)],
            notes,
        )

    def attribute(evidence, grouping, github):
        reference = Reference(
            9,
            1,
            19,
            42,
            BASE,
            "https://github.com/org/repo/actions/runs/9/job/19",
            "matching_baseline_failure",
            excerpt=f"Evidence contained {TOKEN}",
        )
        if flaky:
            rerun = Reference(
                10,
                2,
                13,
                42,
                SHA,
                "https://github.com/org/repo/actions/runs/10/job/13",
                "passing_pr_rerun",
            )
            verdict = Verdict(
                grouping.groups[0].group_id,
                "possible flaky behavior",
                ["Comparable attempts produced different outcomes."],
                [],
                [rerun],
            )
            return Attribution(
                BASE, "main", [verdict], grouping.ungrouped_occurrence_count
            )
        verdict = Verdict(
            grouping.groups[0].group_id,
            "observed pre-existing failure",
            ["A comparable baseline reproduced the failure."],
            [reference],
            [],
        )
        return Attribution(BASE, "main", [verdict], grouping.ungrouped_occurrence_count)

    monkeypatch.setattr(cli.GitHubClient, "collect", collect)
    monkeypatch.setattr(cli, "attribute_failures", attribute)
    monkeypatch.setattr(cli, "github_token", lambda: TOKEN)


def test_terminal_report_explains_incomplete_analysis_and_next_steps(monkeypatch):
    fixture(monkeypatch)
    result = CliRunner().invoke(cli.app, ["ingest", URL])
    assert result.exit_code == 0
    assert "Failed checks observed: 2 job attempts" in result.stdout
    assert "Analysis incomplete" in result.stdout
    assert "Logs unavailable: 1" in result.stdout
    assert "observed pre-existing failure" in result.stdout
    assert "https://github.com/org/repo/actions/runs/9/job/19" in result.stdout
    assert "Review the linked base failure" in result.stdout
    assert "Job 12 logs unavailable" in result.stderr
    assert TOKEN not in result.output
    assert "\x1b" not in result.output and "\u202e" not in result.output


def test_markdown_escapes_untrusted_content_and_keeps_github_links(monkeypatch):
    fixture(monkeypatch)
    result = CliRunner().invoke(cli.app, ["ingest", "--format", "markdown", URL])
    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout.startswith("# FailMatrix CI report")
    assert (
        "[Job 11](https://github.com/org/repo/actions/runs/10/job/11)" in result.stdout
    )
    assert (
        "[Baseline](https://github.com/org/repo/actions/runs/9/job/19)" in result.stdout
    )
    assert "[click](https://evil.test)" not in result.stdout
    assert "javascript:" not in result.stdout
    assert "&lt;img src=x&gt;" in result.stdout
    assert "## Collection notes" in result.stdout
    assert TOKEN not in result.stdout


def test_repeated_reports_redact_private_copies_without_changing_inputs():
    steps = [{"name": f"Run {TOKEN}", "api_key": "unsafe-value"}]
    job = Job({"id": 11, "steps": steps, "labels": (TOKEN,)}, "unavailable")
    metadata = {"id": 10, "head_sha": SHA, "conclusion": "failure"}
    run = Run(metadata, [Attempt(1, metadata, [job])])
    evidence = Evidence(parse_target(URL), runs=[run], notes=[TOKEN])
    grouping, classifications = group_failures(evidence)
    attribution = Attribution(None, None, [], grouping.ungrouped_occurrence_count)
    inputs = (evidence, grouping, classifications, attribution)
    original = deepcopy(inputs)

    report = build_report(*inputs, Redactor(TOKEN))
    again = build_report(*inputs, Redactor(TOKEN))
    assert json.dumps(report) == json.dumps(again)
    assert report["notes"] == ["[redacted]"]
    result = report["runs"][0]["attempts"][0]["jobs"][0]["metadata"]
    assert result["steps"] == [{"name": "Run [redacted]", "api_key": "[redacted]"}]
    assert result["labels"] == ["[redacted]"]
    result["steps"].clear()
    assert inputs == original
    assert report != again


def test_json_formats_preserve_schema_and_redact_all_nested_evidence(monkeypatch):
    fixture(monkeypatch)
    legacy = CliRunner().invoke(cli.app, ["ingest", "--json", URL])
    explicit = CliRunner().invoke(cli.app, ["ingest", "--format", "json", URL])
    assert legacy.exit_code == explicit.exit_code == 0
    for value in [TOKEN, "unsafe-value", "\\u001b", "\\u202e"]:
        assert value not in legacy.stdout
    report = json.loads(legacy.stdout)
    assert report == json.loads(explicit.stdout)
    assert report["summary"]["failed_check_count"] == 2
    assert report["summary"]["failed_attempt_count"] == 1
    assert report["summary"]["failed_run_count"] == 1
    assert report["summary"]["failed_runs_without_checks"] == 0
    assert report["summary"]["analysis_status"] == "incomplete"
    assert report["grouping"]["unique_failure_count"] == 1
    verdict = report["attribution"]["verdicts"][0]
    assert verdict["recommended_next_step"].startswith("Review")
    assert verdict["baselines"][0]["excerpt"] == "Evidence contained [redacted]"
    assert report["runs"][0]["attempts"][0]["jobs"][0]["classification"]["fingerprint"]


def test_invalid_format_does_not_echo_input():
    result = CliRunner().invoke(cli.app, ["ingest", "--format", TOKEN, URL])
    assert result.exit_code == 1
    assert TOKEN not in result.output


@pytest.mark.parametrize("format_name", ["terminal", "markdown"])
def test_passing_rerun_keeps_failed_attempt_in_summary(monkeypatch, format_name):
    fixture(monkeypatch, flaky=True)
    result = CliRunner().invoke(cli.app, ["ingest", "--format", format_name, URL])
    assert result.exit_code == 0
    assert "Failed checks observed: 1 job attempt." in result.stdout
    assert "Failed workflow attempts: 1 of 2 collected." in result.stdout
    assert "Runs whose latest attempt failed: 0 of 1." in result.stdout
    assert "Attribution: possible flaky behavior" in result.stdout


def test_passing_rerun_preserves_both_attempts_and_latest_run_count(monkeypatch):
    fixture(monkeypatch, flaky=True)
    result = CliRunner().invoke(cli.app, ["ingest", "--json", URL])
    assert result.exit_code == 0
    report = json.loads(result.stdout)
    summary = report["summary"]
    assert summary["failed_check_count"] == 1
    assert summary["failed_attempt_count"] == 1
    assert summary["failed_run_count"] == 0
    first, latest = report["runs"][0]["attempts"]
    assert (first["number"], first["metadata"]["conclusion"]) == (1, "failure")
    assert (latest["number"], latest["metadata"]["conclusion"]) == (2, "success")
    verdict = report["attribution"]["verdicts"][0]
    assert verdict["verdict"] == "possible flaky behavior"
    assert verdict["pr_reruns"][0]["job_id"] == 13


def test_flaky_next_step_compares_attempts_and_logs(monkeypatch):
    fixture(monkeypatch, flaky=True)
    result = CliRunner().invoke(cli.app, ["ingest", "--format", "markdown", URL])
    assert result.exit_code == 0
    assert "Attribution: possible flaky behavior" in result.stdout
    assert (
        "[Job 11](https://github.com/org/repo/actions/runs/10/job/11)" in result.stdout
    )
    assert (
        "[PR rerun](https://github.com/org/repo/actions/runs/10/job/13)"
        in result.stdout
    )
    assert "Next step: Compare linked attempts and their logs." in result.stdout


@pytest.mark.parametrize("markdown", [False, True])
@pytest.mark.parametrize(
    ("count", "suffix", "group_sizes"), [(0, "s", ()), (1, "", (1,)), (2, "s", (1, 2))]
)
def test_report_count_grammar(count, suffix, group_sizes, markdown):
    report = {
        "summary": {
            "run_count": count,
            "attempt_count": count,
            "job_count": count,
            "failed_check_count": count,
            "failed_attempt_count": count,
            "failed_run_count": count,
            "analysis_status": "complete_for_collected_runs",
            "failed_runs_without_checks": 0,
            "workflow_failures_without_jobs": [],
            "log_status_counts": {},
            "recommended_next_steps": [],
        },
        "pull_request": None,
        "grouping": {
            "occurrence_count": sum(group_sizes),
            "unique_failure_count": count,
            "ungrouped_occurrence_count": 0,
            "groups": [
                {
                    "group_id": f"F{i}",
                    "category": "test",
                    "occurrence_count": group_size,
                    "occurrences": [],
                }
                for i, group_size in enumerate(group_sizes)
            ],
            "ungrouped": [],
        },
        "attribution": {"verdicts": []},
        "notes": [],
    }
    rendered = render_text(report, markdown=markdown)
    assert (
        f"Collected {count} run{suffix}, {count} attempt{suffix}, {count} job{suffix}."
        in rendered
    )
    assert f"Failed checks observed: {count} job attempt{suffix}." in rendered
    assert f"Failed workflow attempts: {count} of {count} collected." in rendered
    assert f"Runs whose latest attempt failed: {count} of {count}." in rendered
    assert (
        f"Failure grouping: {sum(group_sizes)} occurrence{suffix}, "
        f"{count} unique supported failure{suffix}, 0 ungrouped." in rendered
    )
    if count:
        heading = "## F0  test  1 occurrence" if markdown else "F0  test  1 occurrence"
        assert heading in rendered.splitlines()
    if count == 2:
        heading = (
            "## F1  test  2 occurrences" if markdown else "F1  test  2 occurrences"
        )
        assert heading in rendered.splitlines()


@pytest.mark.parametrize(
    ("log", "verdict_name", "expected_snippet"),
    [
        (
            "FAIL: //tests/pallas:pallas_shape_poly_test_tpu (Aborted)\n"
            "INFO: Build completed, 1 test FAILED, 24240 total actions\n",
            "inconclusive",
            "Inspect the failed test output in the linked job log",
        ),
        (
            "FAIL: //tests/pallas:pallas_shape_poly_test_tpu (Aborted)\n"
            "INFO: Build completed, 1 test FAILED, 24240 total actions\n",
            "suspected PR regression",
            "Inspect the failed test output in the linked job log",
        ),
        (
            "FAILED tests/test_cart.py::test_item - AssertionError: expected stock\n",
            "inconclusive",
            "Open the failed test and source frame to reproduce the assertion locally.",
        ),
        (
            "FAILED tests/test_cart.py::test_item\n"
            "Traceback (most recent call last):\n"
            '  File "tests/test_cart.py", line 12, in test_item\n'
            "RuntimeError: boom\n",
            "suspected PR regression",
            "Open the failed test and source frame to reproduce the assertion locally.",
        ),
    ],
)
def test_test_failure_advice_matches_available_trace_or_assertion(
    log, verdict_name, expected_snippet
):
    metadata = {"id": 10, "head_sha": SHA, "workflow_id": 1, "name": "CI"}
    job = Job(
        {"id": 11, "name": "test", "status": "completed", "conclusion": "failure"},
        "downloaded",
        log,
    )
    attempt = Attempt(1, {"head_sha": SHA, "conclusion": "failure"}, [job])
    evidence = Evidence(parse_target(URL), None, [Run(metadata, [attempt])])
    grouping, classifications = group_failures(evidence)
    verdict = Verdict(
        grouping.groups[0].group_id,
        verdict_name,
        ["Base revision is unavailable."],
        [],
        [],
    )
    report = build_report(
        evidence,
        grouping,
        classifications,
        Attribution(None, None, [verdict], 0),
        Redactor(),
    )
    step = report["attribution"]["verdicts"][0]["recommended_next_step"]
    assert expected_snippet in step
    if "linked job log" in expected_snippet:
        assert "source frame" not in step
        assert "assertion" not in step.lower()


def test_ungrouped_aborted_test_does_not_suggest_missing_assertion():
    metadata = {"id": 10, "head_sha": SHA, "workflow_id": 1, "name": "CI"}
    job = Job(
        {"id": 11, "name": "test", "status": "completed", "conclusion": "failure"},
        "downloaded",
        "FAIL: //tests/pallas:pallas_shape_poly_test_tpu (Aborted)\n",
    )
    attempt = Attempt(1, {"head_sha": "3" * 40, "conclusion": "failure"}, [job])
    evidence = Evidence(parse_target(URL), None, [Run(metadata, [attempt])])
    grouping, classifications = group_failures(evidence)
    report = build_report(
        evidence,
        grouping,
        classifications,
        Attribution(None, None, [], grouping.ungrouped_occurrence_count),
        Redactor(),
    )
    rendered = render_text(report)
    assert "Inspect the failed test output in the linked job log" in rendered
    assert "source frame" not in rendered
