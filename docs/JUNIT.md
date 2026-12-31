# Import local JUnit results

In a trusted pytest suite, add this fixture to `conftest.py` to record each
exact node ID, including parameter values and spaces.

```python
import pytest


@pytest.fixture(autouse=True)
def junit_nodeid(request, record_property):
    record_property("failmatrix_nodeid", request.node.nodeid)
```

In the CI test step, generate the report with
`pytest -o junit_family=xunit1 --junitxml=results.xml`. After obtaining the
report locally, create `metadata.json` using the
[sample manifest](../examples/flaky/test-results.json). Remove its `results`
field and replace the execution IDs, commit, and context with values from
the actual test step. Set `complete` to false unless the producer verified
coverage of the intended selection.

```sh
failmatrix ingest https://github.com/OWNER/REPO/actions/runs/RUN_ID --save-history
failmatrix history import-test-results metadata.json --junit results.xml --trust-source
failmatrix flaky --repo OWNER/REPO --format json
```

The importer checks the saved GitHub job identity and commit, and checks
the step number against available step metadata. Use
`--allow-private-history` for non-public results. Only trust a report and
metadata from a producer you control. GitHub job metadata cannot attest
local XML or the asserted test outcomes.

This supports UTF-8 reports with a `testsuite` or `testsuites` root. Each
testcase must have one `failmatrix_nodeid` property. A testcase with no
failure, error, or skip marker represents a pass. Duplicate identities,
conflicting outcomes, and runner-specific result markers are rejected.
Each input file is limited to 1 MiB and each report to 5,000 cases. DTDs
are rejected. Failure bodies and captured output are discarded. Sensitive
identity text is rejected before writing to history.
