"""The HTML served before JavaScript runs carries our title and description, not Streamlit's."""

from pathlib import Path

import pytest
import streamlit

from app import seo

INDEX = Path(streamlit.__file__).parent / "static" / "index.html"


def test_rewrites_the_installed_streamlit_page():
    html = seo.rewrite(INDEX.read_text(encoding="utf-8"))
    assert f"<title>{seo.TITLE}</title>" in html
    assert html.count("<title>") == 1
    assert f'<meta name="description" content="{seo.DESCRIPTION}" />' in html
    assert "You need to enable JavaScript" not in html
    assert '<div id="root"></div>' in html
    assert "noindex" not in html
    assert seo.rewrite(html) == html  # running it twice changes nothing


def test_fails_loudly_when_the_page_layout_changes():
    with pytest.raises(ValueError, match="title"):
        seo.rewrite("<html></html>")
