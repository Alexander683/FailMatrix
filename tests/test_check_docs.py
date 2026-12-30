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

import runpy
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / ".github/scripts/check_docs.py"
validate_repo = runpy.run_path(str(SCRIPT))["validate_repo"]


@pytest.mark.parametrize(
    "markdown",
    [
        'See `[example](missing.md)` and ``<a href="missing"> ` text``.',
        "[read](<docs/a b.md>) and [read](docs/a%20b.md)",
        "# Heading With `code` & Punctuation!\n[x](#heading-with-code--punctuation)",
    ],
)
def test_valid_markdown(tmp_path, markdown):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/a b.md").write_text("# Title")
    (tmp_path / "README.md").write_text(markdown)
    assert validate_repo(tmp_path) == []


def test_reports_real_errors_alongside_code(tmp_path):
    (tmp_path / "README.md").write_text(
        "[`example`](missing.md) and `code` [broken](#unknown)"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/bad.svg").write_text("<svg>")
    errors = validate_repo(tmp_path)
    assert len(errors) == 3
    assert "missing target 'missing.md'" in errors[0]
    assert "missing anchor '#unknown'" in errors[1]
    assert "invalid SVG XML" in errors[2]
