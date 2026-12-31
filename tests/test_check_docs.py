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
        "# Tab\t and space\n[x](#tab-and-space)",
        "A code span `over\ntwo lines [example](missing.md)`.",
    ],
)
def test_valid_markdown(tmp_path, markdown):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/a b.md").write_text("# Title")
    (tmp_path / "README.md").write_text(markdown)
    assert validate_repo(tmp_path) == []


@pytest.mark.parametrize(
    ("markdown", "expected"),
    [
        ("[`example`](missing.md)", "missing target 'missing.md'"),
        ("`code` [broken](#unknown)", "missing anchor '#unknown'"),
        ("[nul](docs/a%00b.md)", "missing target 'docs/a%00b.md'"),
        # A backtick without a partner in the same block is an ordinary character
        ("A ` here [x](missing.md)\n# And ` here", "missing target 'missing.md'"),
        ("# A ` here\n[x](missing.md) and ` here", "missing target 'missing.md'"),
        ("- A ` here [x](missing.md)\n- And ` here", "missing target 'missing.md'"),
        (
            "A ` here [x](missing.md)\n```\ncode\n```\nand ` here",
            "missing target 'missing.md'",
        ),
        (r"An escaped \` [x](missing.md) and ` here", "missing target 'missing.md'"),
        ("[x](`missing.md`)", "missing target '`missing.md`'"),
        ("[x](<`missing file.md`>)", "missing target '<`missing file.md`>'"),
        ('<a href="`missing.md`">x</a>', "missing target '`missing.md`'"),
    ],
)
def test_reports_broken_link(tmp_path, markdown, expected):
    (tmp_path / "README.md").write_text(markdown)
    errors = validate_repo(tmp_path)
    assert len(errors) == 1
    assert expected in errors[0]


def test_reports_invalid_svg(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/bad.svg").write_text("<svg>")
    errors = validate_repo(tmp_path)
    assert len(errors) == 1
    assert "invalid SVG XML" in errors[0]


def test_bad_path_does_not_hide_later_errors(tmp_path):
    (tmp_path / "README.md").write_text("[nul](a%00b.md) [x](missing.md)")
    errors = validate_repo(tmp_path)
    assert ["a%00b.md" in errors[0], "missing.md" in errors[1]] == [True, True]
