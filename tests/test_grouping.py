from dataclasses import asdict
from pathlib import Path

from failmatrix.github import Attempt, Evidence, Job, Run, Target
from failmatrix.grouping import group_failures

HEAD = "1" * 40
MERGE = "2" * 40
OLD = "3" * 40
BASE = "4" * 40
ROOT = "https://github.com/org/repo/actions/runs"
LOG = (Path(__file__).parent / "fixtures" / "pytest_failure.log").read_text(
    encoding="utf-8"
)


def failed_job(job_id, log=LOG, status="downloaded", name="Linux / Python 3.11"):
    return Job({"id": job_id, "name": name}, status, log)


def workflow(run_id, jobs, *, sha=HEAD, workflow_id=10, number=1):
    return Run(
        {
            "id": run_id,
            "head_sha": sha,
            "workflow_id": workflow_id,
            "name": f"Workflow {workflow_id}",
            "workflow_url": f"https://api.github.com/repos/org/repo/actions/workflows/{workflow_id}",
        },
        [Attempt(number, {"head_sha": sha}, jobs)],
    )


def evidence(*runs, head=HEAD):
    return Evidence(
        Target("org/repo", "pr", 42),
        {
            "number": 42,
            "head": {"sha": head},
            "base": {"sha": BASE},
            "merge_commit_sha": MERGE,
        },
        list(runs),
    )


def test_duplicates_preserve_workflow_attempt_job_and_excerpt_across_a_matrix():
    windows = LOG.replace(
        "/home/runner/work/shop/shop/tests/test_cart.py",
        r"D:\a\shop\shop\tests\test_cart.py",
    ).replace("line 42", "line 50")
    linux = workflow(100, [failed_job(1), failed_job(2, name="Linux / Python 3.14")])
    linux.attempts.append(Attempt(2, {"head_sha": HEAD}, [failed_job(3)]))
    other = workflow(
        101,
        [failed_job(4, windows, name="Windows / Python 3.13")],
        workflow_id=20,
        sha=MERGE,
    )
    other.attempts[0].jobs[0].metadata["labels"] = ["windows-latest"]

    report, _ = group_failures(evidence(other, linux))
    assert report.occurrence_count == 4
    assert report.unique_failure_count == 1
    assert report.ungrouped_occurrence_count == 0
    (group,) = report.groups
    assert group.occurrence_count == 4
    assert [(item.run_id, item.attempt, item.job_id) for item in group.occurrences] == [
        (100, 1, 1),
        (100, 1, 2),
        (100, 2, 3),
        (101, 1, 4),
    ]
    windows_job = group.occurrences[-1]
    assert windows_job.job_name == "Windows / Python 3.13"
    assert windows_job.runner_labels == ("windows-latest",)
    assert windows_job.workflow_name == "Workflow 20"
    assert windows_job.workflow_id == 20
    assert windows_job.workflow_url.endswith("/workflows/20")
    assert windows_job.run_url == f"{ROOT}/101"
    assert windows_job.attempt_url == f"{ROOT}/101/attempts/1"
    assert windows_job.job_url == f"{ROOT}/101/job/4"
    assert windows_job.evidence_excerpt == "AssertionError: expected 200, got 503"
    assert asdict(report) == asdict(group_failures(evidence(linux, other))[0])


def test_distinct_errors_and_test_ids_do_not_share_a_group():
    run = workflow(
        100,
        [
            failed_job(1),
            failed_job(2, LOG.replace("got 503", "got 504")),
            failed_job(3, LOG.replace("test_checkout", "test_payment")),
        ],
    )
    report, _ = group_failures(evidence(run))
    assert report.unique_failure_count == 3
    assert len({group.group_id for group in report.groups}) == 3
    assert all(group.occurrence_count == 1 for group in report.groups)


def test_unknown_incomplete_and_weak_failures_are_retained_individually():
    run = workflow(
        100,
        [
            failed_job(1, None, "unavailable"),
            failed_job(2, LOG, "truncated"),
            failed_job(3, "##[error]Unexpected result"),
            failed_job(4, "##[error]Unexpected result"),
            failed_job(5, "Error: connection reset by peer"),
            failed_job(6, "Error: connection reset by peer"),
            failed_job(7, "FAILED tests/test_cart.py::test_checkout"),
            failed_job(8, "##[error]Process completed with exit code 1."),
            failed_job(9, None, "unsupported_encoding"),
        ],
    )
    report, classified = group_failures(evidence(run))
    assert report.groups == []
    assert report.occurrence_count == report.ungrouped_occurrence_count == 9
    assert report.unique_failure_count == 0
    assert classified[(100, 1, 2)].category == "test"
    assert [item.reason for item in report.ungrouped] == [
        "unavailable",
        "truncated",
        "unknown_failure",
        "unknown_failure",
        "insufficient_evidence",
        "insufficient_evidence",
        "insufficient_evidence",
        "insufficient_evidence",
        "unsupported_encoding",
    ]
    assert [item.occurrence.job_id for item in report.ungrouped] == list(range(1, 10))


def test_only_current_verified_pr_revision_can_be_grouped():
    current = workflow(100, [failed_job(1)])
    current.attempts.append(Attempt(2, {"head_sha": OLD}, [failed_job(2)]))
    stale = workflow(101, [failed_job(3)], sha=OLD)
    conflicting = workflow(102, [failed_job(4)])
    conflicting.metadata["pull_requests"] = [{"number": 99}]
    no_sha = workflow(103, [failed_job(5)])
    no_sha.attempts[0].metadata.clear()
    report, _ = group_failures(evidence(current, stale, conflicting, no_sha))
    assert [item.job_id for item in report.groups[0].occurrences] == [1]
    assert {item.reason for item in report.ungrouped} == {"unverified_revision"}
    assert len(report.ungrouped) == 4

    direct = Evidence(Target("org/repo", "run", 100), runs=[current])
    report, _ = group_failures(direct)
    assert report.revision is None
    assert report.unique_failure_count == 1
    assert report.groups[0].occurrences[0].job_id == 1
    assert report.ungrouped_occurrence_count == 1
    assert report.ungrouped[0].occurrence.job_id == 2


def test_group_id_changes_with_revision_and_ignores_duplicate_api_records():
    run = workflow(100, [failed_job(1), failed_job(1)])
    first, _ = group_failures(evidence(run, run))
    other = workflow(101, [failed_job(2)], sha=OLD)
    updated, _ = group_failures(evidence(other, head=OLD))
    assert first.occurrence_count == 1
    assert first.groups[0].fingerprint == updated.groups[0].fingerprint
    assert first.groups[0].group_id != updated.groups[0].group_id


def test_non_test_source_diagnostics_can_group():
    log = "src/module.py:7:1: F401 imported but unused"
    run = workflow(100, [failed_job(1, log), failed_job(2, log.replace(":7:", ":9:"))])
    report, _ = group_failures(evidence(run))
    assert report.groups[0].category == "lint"
    assert report.groups[0].occurrence_count == 2


def test_grouping_distinguishes_parameters_with_spaces_and_delimiters():
    first = "tests/test_cli.py::test_arg[a - b]"
    second = "tests/test_cli.py::test_arg[a b]"
    jobs = [
        failed_job(i, f"FAILED {node} - AssertionError: bad")
        for i, node in enumerate((first, second, first), start=1)
    ]
    report, _ = group_failures(evidence(workflow(100, jobs)))
    assert report.ungrouped_occurrence_count == 0
    assert {
        group.occurrences[0].test_id: group.occurrence_count for group in report.groups
    } == {first: 2, second: 1}
