"""The site must be UTF-8 whatever the platform's locale encoding is.

On Windows the locale encoding is a code page such as cp1252, so a `.dot` file or page
written without `encoding=` held bytes `dot` rejected as "not well-formed". Where the
locale is already UTF-8 this test can't tell; the suite runs with
PYTHONWARNDEFAULTENCODING=1 and `error::EncodingWarning`, so an unspecified encoding fails.
"""

import copy
from datetime import UTC, datetime
from html import escape

import pytest

from ucatlas import graphviz
from ucatlas.diagram import write_site
from ucmodel import samples

TEXTS = {
    "table": "Orders \u2014 one row per order, caf\u00e9 \u65e5\u672c \U0001f600",
    "column": "Total \u2014 d\u00e9j\u00e0 vu \u65e5\u672c\u8a9e \U0001f4b0",
}


def with_comments(model: dict) -> dict:
    model = copy.deepcopy(model)
    table = model["table:roundtrip.orders"]
    table["comment"] = TEXTS["table"]
    for column in table["columns"]:
        if column["name"] == "amount":
            column["comment"] = TEXTS["column"]
    return model


@pytest.mark.skipif(graphviz.find("dot") is None, reason="needs Graphviz's dot")
def test_comments_with_dashes_accents_cjk_and_emoji_reach_the_pages_and_dot_files(tmp_path):
    model = with_comments(samples.model("roundtrip"))
    write_site(model, "ucstate_test", tmp_path, datetime(2026, 10, 31, tzinfo=UTC))
    page = (tmp_path / "roundtrip.html").read_bytes().decode("utf-8")
    source = (tmp_path / "roundtrip.dot").read_bytes().decode("utf-8")
    for text in TEXTS.values():
        assert escape(text) in page
        assert text in source
    assert page.count("<svg") == 1 and "\r\n" not in page


def test_the_control_a_cp1252_page_isnt_utf8():
    """Known-bad input: what Windows wrote before. The test above reads UTF-8 and so fails it."""
    with pytest.raises(UnicodeDecodeError):
        TEXTS["table"].encode("cp1252", errors="ignore").decode("utf-8")
