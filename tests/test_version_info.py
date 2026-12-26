"""The version and copyright Windows shows for the .exe."""

import runpy
from pathlib import Path

import pytest

info = runpy.run_path(str(Path(__file__).parents[1] / "packaging" / "version_info.py"))


def test_four_numbers_for_windows():
    assert info["numbers"]("1.2.0-beta.10") == (1, 2, 0, 10)
    assert info["numbers"]("1.2.0") == (1, 2, 0, 0)
    with pytest.raises(SystemExit):
        info["numbers"]("next")


def test_the_details_name_the_version_and_the_copyright():
    text = info["text"]("1.2.0-beta.10")
    compile(text, "version_info.txt", "eval")
    assert "StringStruct('ProductVersion', '1.2.0-beta.10')" in text and "filevers=(1, 2, 0, 10)" in text
    assert "Copyright © 2026 MrRat.com" in text
