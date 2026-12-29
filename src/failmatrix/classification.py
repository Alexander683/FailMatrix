"""Deterministic classification of failed CI job logs."""

import hashlib
import json
import re
from dataclasses import dataclass, replace

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?Z?[ \t]")
_LOCATION = re.compile(r"^([\w./\\-]+\.[\w]+):\d+(?::\d+)?(?=[:\s])")
_RUNNER_PATH = re.compile(
    r"(?:/home/runner/work/|/Users/runner/work/|/__w/|[A-Za-z]:[/\\]a[/\\])"
    r"[^/\\\s]+[/\\][^/\\\s]+[/\\]"
)
_EXCEPTION = re.compile(
    r"^(?P<type>(?:[\w]+\.)*[A-Z]\w*(?:Error|Exception|Failure)|Error|Exception)"
    r"(?::\s*(?P<message>.*))?$"
)
_PYTEST_PREFIX = re.compile(
    r"^(?:FAILED CONSISTENTLY:\s+|(?:FAILED|ERROR)\s+(?:\[\d+(?:\.\d+)?s\]\s+)?)"
    r"(\S+?::[^\s\[\]]+)"
)
_PYTEST_SEPARATOR = re.compile(r"\s+-\s+")
_UNDERSCORES = re.compile(r"^_+\s+((?:test_|Test)\S.*?)\s+_+$")
_TEST = re.compile(
    r"^(?:--- FAIL:\s+(\S+)|(?:FAIL|ERROR):\s+([^\s]+\s+\([^)]+\))|[●✕]\s+(.+))"
)
_FRAME = re.compile(r'^(?:\s+File ".+", line \d+|\s+at\s+\S.+)')
_PYTEST_FRAME = re.compile(r"^(\S+\.py):(\d+):(?:\s+in\s+(\S+)|\s*[\w.]*Error\b)")
_NOISE = re.compile(
    r"^(?:##\[warning\]|::warning\b|warn(?:ing)?(?:\b|:)|npm warn\b|"
    r"retrying\b|will retry\b|attempt \d+/\d+\b|post job cleanup\b|"
    r"process completed with exit code\b|the process .+ failed with exit code\b|"
    r"command (?:failed|exited) with (?:exit code|status)\b|"
    r"error: test failed, to rerun\b|"
    r"##\[error\]finishing:|no test coverage found\b|"
    r"pip's dependency resolver does not currently take into account|"
    r"\[OSDC\] Step script exited with code\b)",
    re.IGNORECASE,
)
_DIAGNOSTIC_WARNING = re.compile(r"^\S+:\d+(?::\d+)?:\s*warning\b", re.I)
_RULES = tuple(
    (category, re.compile(pattern, re.IGNORECASE))
    for category, pattern in (
        (
            "repository_policy",
            r"\b(?:PR|pull request) title (?:must|does not|is invalid)"
            r"|\b(?:repository|branch protection) policy (?:violation|rejected)"
            r"|\bGH013: repository rule violations\b"
            r"|\b(?:CLA|contributor license agreement) (?:is required|not signed)"
            r"|\b(?:blocked|rejected) by (?:a )?repository ruleset",
        ),
        (
            "performance",
            r"^(?:(?:error|failure):\s*)?(?:performance|benchmark) regression"
            r"(?:s)? (?:detected|exceeded)\b"
            r"|\b(?:benchmark|latency|throughput)\b.*\bexceeds? (?:the )?"
            r"(?:allowed |regression )?threshold\b",
        ),
        (
            "permission",
            r"permission denied|access denied|operation not permitted|\bEACCES\b"
            r"|PermissionError\b|authentication failed|authorization failed"
            r"|\bHTTP (?:401|403)\b",
        ),
        (
            "resource",
            r"out of memory|oomkilled|\bENOMEM\b|\bENOSPC\b|no space left on device"
            r"|cannot allocate memory|MemoryError\b",
        ),
        (
            "timeout",
            r"\btimed out\b|\btimeout(?:error| expired| exceeded)\b|deadline exceeded"
            r"|exceeded (?:its |the )?(?:maximum )?time limit",
        ),
        (
            "network",
            r"connection (?:refused|reset|aborted)|could not resolve host"
            r"|temporary failure in name resolution"
            r"|failed to establish a new connection"
            r"|\b(?:ECONNRESET|ECONNREFUSED|ENOTFOUND|EAI_AGAIN)\b"
            r"|network is unreachable|certificate verify failed",
        ),
        (
            "dependency",
            r"no matching distribution|could not find a version that satisfies"
            r"|resolutionimpossible|unsatisfiable|unable to resolve dependenc"
            r"|cannot find module|ModuleNotFoundError|ERR_MODULE_NOT_FOUND"
            r"|could not resolve (?:dependencies|package)|\bERESOLVE\b",
        ),
        (
            "typecheck",
            r"\b(?:error\s+)?TS\d{4}\b|\[(?:arg-type|assignment|return-value|"
            r"call-arg|union-attr|attr-defined|override|operator|name-defined|valid-type|"
            r"import-not-found)\]|incompatible type|type .+ is not assignable",
        ),
        (
            "lint",
            r"\b(?:ruff|flake8|eslint|pylint)\b.*(?:error|found|failed)"
            r"|^Found \d+ errors?\.$|would reformat|would be reformatted"
            r"|^[\w./\\-]+:\d+:\d+:\s+[A-Z]{1,4}\d{2,4}\s+\S"
            r"|^\S.*:\d+(?::\d+)?\s+error\s+.+\s+(?:@[\w-]+/)?[\w-]+/[\w-]+$",
        ),
        (
            "configuration",
            r"invalid (?:configuration|config file)|failed to (?:parse|load)"
            r" (?:the )?(?:configuration|config file)|unknown (?:configuration )?option"
            r"|configuration file .+ not found|unrecognized arguments"
            r"|yaml(?:exception|error)"
            r"|missing required (?:environment variable|configuration)",
        ),
        (
            "build",
            r"fatal error:|compilation (?:failed|terminated)|undefined reference"
            r"|linker command failed|failed to build|could not compile|\bSyntaxError\b"
            r"|\berror(?:\[[A-Z]\d+\])?:.+(?:expected |cannot compile|undeclared)"
            r"|^[\w./\\-]+\.(?:c|cc|cpp|rs|go|java):\d+(?::\d+)?:\s+error:",
        ),
        (
            "test",
            r"\bAssertionError\b|assertion (?:failed|error)|\btests? failed\b"
            r"|^FAIL\s+\S.*\.(?:test|spec)\.\w+",
        ),
    )
)
_GENERIC = re.compile(
    r"^(?:error|fatal)(?:\b|:)|:\d+(?::\d+)?:\s+(?:error|fatal)\b", re.I
)
_SUPPORTED = {"downloaded", "truncated", "timed_out", "interrupted"}


@dataclass(frozen=True)
class Classification:
    evidence_status: str
    category: str | None = None
    message: str | None = None
    test_ids: tuple[str, ...] = ()
    exception_type: str | None = None
    stack_trace: tuple[str, ...] = ()
    failed_step: str | None = None
    fingerprint: str | None = None
    primary_test_id: str | None = None


@dataclass(frozen=True)
class _Finding:
    category: str
    message: str
    step: str | None
    exception: str | None
    test_id: str | None
    trace: tuple[str, ...]
    strength: int


def _normalize(message: str) -> str:
    message = _RUNNER_PATH.sub("", message)
    message = _LOCATION.sub(r"\1", message)
    message = re.sub(r"(?<= at )0x[0-9a-fA-F]+(?=>|\b)", "<address>", message)
    return " ".join(message.split())


def _fingerprint(finding: _Finding, test_id: str | None) -> str:
    message = _normalize(finding.message)
    site = ""
    if finding.trace:
        frame = (
            finding.trace[-1]
            if finding.trace[0].startswith("Traceback")
            else finding.trace[0]
        )
        site = _RUNNER_PATH.sub("", frame.strip()).replace("\\", "/")
        site = re.sub(r'(?<=File ")[^"]*?/(?:site|dist)-packages/', "", site)
        site = re.sub(r", line \d+|(?<=\w):\d+:\d+(?=\)|$)", "", site)
    fields = [finding.category, test_id, finding.exception, message, site]
    canonical = json.dumps(fields, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _pytest_summary(line: str) -> tuple[str, str | None] | None:
    prefix = _PYTEST_PREFIX.match(line)
    if not prefix:
        return None

    # Parameter IDs can contain nested brackets and even the diagnostic separator.
    # Scan once so a truncated ID cannot be mistaken for a shorter test name.
    end = prefix.end()
    if line.startswith("[", end):
        depth = 0
        for i in range(end, len(line)):
            if line[i] == "[":
                depth += 1
            elif line[i] == "]":
                if depth > 1:
                    depth -= 1
                # A literal ] can occur inside an ID such as test_arg[a]b].
                elif i + 1 == len(line) or _PYTEST_SEPARATOR.match(line, i + 1):
                    end = i + 1
                    break
        else:
            return None

    node = line[prefix.start(1) : end]
    if end == len(line):
        return node, None
    separator = _PYTEST_SEPARATOR.match(line, end)
    if not separator:
        return None
    return node, line[separator.end() :]


def _test_matches(node: str, label: str) -> bool:
    qualified, bracket, params = node.split("::", 1)[-1].partition("[")
    suffix = bracket + params
    return label in {
        node,
        qualified.replace("::", ".") + suffix,
        qualified.rsplit("::", 1)[-1] + suffix,
    }


def classify_log(
    log: str | None, log_status: str, failed_step: str | None = None
) -> Classification:
    """Classify the strongest observed failure and retain evidence provenance."""
    if log_status not in _SUPPORTED or not log:
        return Classification(log_status, failed_step=failed_step)
    if "\0" in log:
        return Classification("unsupported_content", failed_step=failed_step)
    lines = log.splitlines()
    if log_status != "downloaded" and not log.endswith(("\n", "\r")):
        lines = lines[:-1]

    finding = None
    test_ids: list[str] = []
    step = failed_step
    test_id = None
    trace: list[str] = []
    source_assertion = None
    cleanup = False
    attach_frames = False
    confirmed_ids: list[str] = []
    for raw in lines:
        content = _TIMESTAMP.sub("", _ANSI.sub("", raw))
        line = content.strip()
        if line.startswith(("##[group]", "::group::")):
            label = re.split(r"##\[group\]|::group::", line, maxsplit=1)[1].strip()
            if label.lower().startswith(("run ", "post ")):
                step = label
                test_id = None
                trace = []
                source_assertion = None
                attach_frames = False
                cleanup = label.lower().startswith("post ")
            continue
        if line.lower().startswith("post job cleanup"):
            cleanup = True
        if cleanup or not line or _NOISE.match(line) or _DIAGNOSTIC_WARNING.match(line):
            continue
        marked_error = line.startswith(("##[error]", "::error"))
        line = re.sub(r"^(?:##\[error\]|::error(?: [^:]*)?::)\s*", "", line)
        if _NOISE.match(re.sub(r"^error:\s*", "", line, flags=re.I)):
            continue

        summary = _pytest_summary(line)
        if line.startswith("FAILED CONSISTENTLY:"):
            if summary and summary[1] is None and ".py::" in summary[0]:
                if summary[0] not in confirmed_ids:
                    confirmed_ids.append(summary[0])
            continue
        test = _TEST.match(line)
        section = _UNDERSCORES.match(line)
        if section and section[1].startswith(("test", "Test")):
            test_id = section[1]
            trace = []
            source_assertion = None
            continue
        if summary or test:
            if summary:
                test_id = summary[0]
            else:
                assert test is not None
                test_id = next(group for group in test.groups() if group)
            if test_id not in test_ids:
                test_ids.append(test_id)
            trace = []
        if line.startswith("Traceback (most recent call last):"):
            trace = [line]
            continue
        pytest_frame = _PYTEST_FRAME.match(line)
        if _FRAME.match(content) or pytest_frame:
            frame = line
            if pytest_frame:
                filename, number, function = pytest_frame.groups()
                frame = f'File "{filename}", line {number}'
                if function:
                    frame += f", in {function}"
            if len(trace) < 50:
                trace.append(frame)
            if finding and attach_frames:
                finding = replace(finding, trace=tuple(trace))
            continue
        if line.startswith(">") and line[1:].lstrip().startswith("assert "):
            source_assertion = line[1:].lstrip()
            continue
        attach_frames = False

        message = (summary[1] or line) if summary else line
        if test and test[1]:
            message = f"--- FAIL: {test_id}"
        message = re.sub(r"^E\s{2,}", "", message)
        if message == "AssertionError" and source_assertion and not summary:
            message = f"AssertionError: {source_assertion}"
        exception = _EXCEPTION.match(message)
        category = next((name for name, rule in _RULES if rule.search(message)), None)
        if category is None and (test_id or summary):
            if exception or summary or test:
                category = "test"
        if category is None and test_id and message.startswith("assert "):
            category = "test"
        if category is None and (exception or marked_error or _GENERIC.search(message)):
            category = "unknown"
        if category is None:
            continue

        strength = 1 if category == "unknown" else 3
        if summary:
            strength = (
                4 if summary[1] and (not exception or exception["message"]) else 2
            )
        if test_id and (
            (exception and exception["message"]) or message.startswith("assert ")
        ):
            strength = 5
        elif exception and not exception["message"]:
            strength = 2
        if test and not exception:
            strength = 2
        if re.match(r"^npm (?:error|ERR!) code \S+$", message, re.I):
            strength = 2
        candidate = _Finding(
            category,
            message,
            step,
            exception["type"] if exception else None,
            test_id,
            tuple(trace)
            if exception or (test_id and message.startswith("assert "))
            else (),
            strength,
        )
        if finding is None or candidate.strength > finding.strength:
            finding = candidate
            attach_frames = bool(
                exception or (test_id and message.startswith("assert "))
            )
            if attach_frames:
                trace = list(candidate.trace)
                continue
        trace = []

    if finding is None:
        return Classification(
            log_status, test_ids=tuple(test_ids), failed_step=failed_step
        )
    primary_test = finding.test_id
    if primary_test is None and finding.category == "test" and len(test_ids) == 1:
        primary_test = test_ids[0]
    if primary_test:
        possible = [name for name in test_ids if _test_matches(name, primary_test)]
        if len(possible) == 1:
            primary_test = possible[0]
        aliases = [
            name
            for name in confirmed_ids
            if name == primary_test or name.endswith("/" + primary_test)
        ]
        if len(aliases) == 1:
            test_ids = [name for name in test_ids if name != primary_test]
            primary_test = aliases[0]
        if primary_test not in test_ids:
            test_ids.insert(0, primary_test)
    return Classification(
        log_status,
        finding.category,
        finding.message,
        tuple(test_ids),
        finding.exception,
        finding.trace,
        failed_step or finding.step,
        _fingerprint(finding, primary_test),
        primary_test,
    )
