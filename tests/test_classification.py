from pathlib import Path

import pytest

from failmatrix.classification import classify_log

FIXTURES = Path(__file__).parent / "fixtures"


def test_extracts_test_context_and_python_trace():
    log = (FIXTURES / "pytest_failure.log").read_text(encoding="utf-8")
    result = classify_log(log, "downloaded")
    assert result.category == "test"
    assert result.test_ids == ("tests/test_cart.py::test_checkout",)
    assert result.exception_type == "AssertionError"
    assert result.message == "AssertionError: expected 200, got 503"
    assert result.failed_step == "Run pytest -q"
    assert result.stack_trace[0] == "Traceback (most recent call last):"
    assert "test_cart.py" in result.stack_trace[1]


def test_extracts_dependency_failure_and_javascript_trace():
    log = (FIXTURES / "npm_ci_failure.log").read_text(encoding="utf-8")
    result = classify_log(log, "downloaded")
    assert result.category == "dependency"
    assert result.exception_type == "Error"
    assert result.message == "Error: Cannot find module '@example/compiler'"
    assert len(result.stack_trace) == 2
    assert result.failed_step == "Run npm ci"


@pytest.mark.parametrize(
    ("line", "category"),
    [
        ("FAILED tests/test_math.py::test_add - AssertionError: 2 != 3", "test"),
        ("src/main.cpp:8:4: error: use of undeclared identifier 'x'", "build"),
        ("ERROR: No matching distribution found for demo", "dependency"),
        ("curl: Could not resolve host: packages.example", "network"),
        ("OSError: [Errno 28] No space left on device", "resource"),
        ("##[error]The operation timed out", "timeout"),
        ("src/main.py:4:1: F401 imported but unused", "lint"),
        (
            "src/main.ts(12,4): error TS2322: Type 'string' is not assignable",
            "typecheck",
        ),
        ("Error: invalid configuration syntax", "configuration"),
        ("PermissionError: [Errno 13] Permission denied", "permission"),
        ("##[error]Unexpected service state", "unknown"),
    ],
)
def test_classifies_supported_failure_categories(line, category):
    result = classify_log(line, "downloaded")
    assert result.category == category
    assert len(result.fingerprint) == 64


def test_ignores_warning_retry_and_exit_wrappers():
    log = "\n".join(
        (
            "##[warning]Network is unreachable",
            "WARNING: Retrying after connection refused",
            "main.c:4:2: warning: unknown option",
            "Retrying connection refused",
            "src.js:20 warning use let no-var",
            "##[error]Process completed with exit code 1.",
            "Error: command failed with exit code 1",
        )
    )
    result = classify_log(log, "downloaded", "install")
    assert result.category is None
    assert result.fingerprint is None
    assert result.failed_step == "install"


@pytest.mark.parametrize(
    "status", ["unavailable", "budget_exhausted", "unsupported_encoding"]
)
def test_missing_or_unsupported_data_remains_unclassified(status):
    result = classify_log(None, status, "test")
    assert result.evidence_status == status
    assert result.category is None
    assert result.fingerprint is None
    assert result.failed_step == "test"


def test_truncation_classifies_complete_lines_only():
    log = "AssertionError: expected a value\nPermissionError: per"
    result = classify_log(log, "truncated")
    assert result.evidence_status == "truncated"
    assert result.category == "test"
    assert classify_log("PermissionError: per", "truncated").category is None
    assert (
        classify_log("Error:\0payload", "downloaded").evidence_status
        == "unsupported_content"
    )


def test_fingerprint_ignores_ansi_timestamps_runner_paths_and_trace_line_offsets():
    log = (FIXTURES / "pytest_failure.log").read_text(encoding="utf-8")
    changed = (
        log.replace("2026-12-26", "2026-12-27")
        .replace("/shop/shop/", "/alternate/alternate/")
        .replace("line 42", "line 108")
        .replace("AssertionError", "\x1b[31mAssertionError\x1b[0m")
    )
    original = classify_log(log, "downloaded").fingerprint
    assert original
    assert classify_log(changed, "downloaded").fingerprint == original
    assert (
        classify_log(log.replace("got 503", "got 500"), "downloaded").fingerprint
        != original
    )
    assert (
        classify_log(
            log.replace("test_checkout", "test_save"), "downloaded"
        ).fingerprint
        != original
    )


def test_extracts_go_and_unittest_cases():
    go = "--- FAIL: TestCreate/negative (0.00s)\n    item_test.go:7: assertion failed"
    unittest = (
        "FAIL: test_create (tests.test_items.ItemTests)\n"
        "AssertionError: expected one item"
    )
    assert classify_log(go, "downloaded").test_ids == ("TestCreate/negative",)
    assert classify_log(go.splitlines()[0], "downloaded").category == "test"
    assert classify_log(unittest, "downloaded").test_ids == (
        "test_create (tests.test_items.ItemTests)",
    )


@pytest.mark.parametrize(
    "node",
    [
        "tests/test_cli.py::test_arg",
        "tests/[v2]/test_cli.py::test_arg",
        "tests/test_cli.py::test_arg[a]b]",
        "tests/test_cli.py::test_arg[a b]",
        "tests/test_cli.py::TestCLI::test_arg[a [b - c] d]",
        "tests/test_cli.py::test_arg[a - b]",
        "tests/test_cli.py::test_arg[case::one - two]",
    ],
)
def test_pytest_summary_separates_node_from_diagnostic(node):
    message = "AssertionError: bad - expected [x] instead"
    result = classify_log(f"FAILED {node} - {message}", "downloaded")
    assert result.primary_test_id == node
    assert result.test_ids == (node,)
    assert result.message == message
    assert result.exception_type == "AssertionError"


def test_pytest_section_matches_a_bracketed_path_and_literal_closing_bracket():
    node = "tests/[v2]/test_cli.py::TestCLI::test_arg[a]b c]"
    log = f"___ TestCLI.test_arg[a]b c] ___\nE   AssertionError: bad\nFAILED {node}"
    result = classify_log(log, "downloaded")
    assert result.primary_test_id == node
    assert result.test_ids == (node,)


def test_timed_pytest_error_without_a_diagnostic_preserves_the_parameter():
    node = "test_cli.py::test_arg[one two]"
    result = classify_log(f"ERROR [0.12s] {node}", "downloaded")
    assert result.primary_test_id == node


@pytest.mark.parametrize("suffix", ["[a - b", "[a [b]", "[a b] extra", " stray", "]"])
def test_malformed_pytest_summary_does_not_guess_a_partial_id(suffix):
    line = f"FAILED test_cli.py::test_arg{suffix} - AssertionError: bad"
    result = classify_log(line, "downloaded")
    assert result.primary_test_id is None
    assert result.test_ids == ()


def test_long_pytest_parameter_with_repeated_delimiters():
    node = "test_cli.py::test_arg[" + "x - [y] " * 10_000 + "]"
    result = classify_log(f"FAILED {node} - AssertionError: bad", "downloaded")
    assert result.primary_test_id == node
    assert result.message == "AssertionError: bad"


def test_pytest_section_keeps_double_colons_inside_the_parameter():
    node = "tests/test_cli.py::TestCLI::test_arg[x::y z]"
    log = (
        "___ TestCLI.test_arg[x::y z] ___\n"
        "E   AssertionError: bad\n"
        f"FAILED {node} - AssertionError: bad"
    )
    result = classify_log(log, "downloaded")
    assert result.primary_test_id == node
    assert result.test_ids == (node,)


def test_consistent_failure_preserves_full_parameterized_path():
    node = "test_cli.py::test_arg[a - b]"
    log = f"FAILED {node} - AssertionError: bad\nFAILED CONSISTENTLY: tests/{node}"
    result = classify_log(log, "downloaded")
    assert result.primary_test_id == f"tests/{node}"
