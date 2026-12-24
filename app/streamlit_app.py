"""Fighterprints: pick two fighters, see their prints and how similar they are."""

import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so "app" and "ufc" import when run by streamlit

from app.conn import DatabaseUnavailable, query
from app.data import default_pair, has_data, list_fighters, print_payload, style_breakdown
from app.render import show_prints
from app.seo import TITLE

st.set_page_config(
    page_title=TITLE,
    page_icon=str(Path(__file__).parent / "static" / "favicon.png"),
    layout="wide",
)

PAGE_CSS = """<style>
header[data-testid="stHeader"], div[data-testid="stToolbar"], div[data-testid="stDecoration"],
div[data-testid="stStatusWidget"], #MainMenu, footer { display: none !important; }
.block-container { padding: 36px 32px 40px !important; max-width: 1180px !important; }
.sheet-head { margin: 0 0 24px; }
.sheet-head h1 { margin: 0; padding: 0; font-size: clamp(36px, 5vw, 64px); font-weight: 600; line-height: 1;
                 letter-spacing: -0.025em; color: #111418; }
.sheet-head p { margin: 14px 0 0; max-width: 34em; font-size: 18px; line-height: 1.4; color: #3b424c; }
/* the two pickers share the prints' grid: 5 : 2 : 5, same gap as the component's grid */
div[data-testid="stHorizontalBlock"] { gap: 32px !important; flex-wrap: nowrap !important; }
div[data-testid="stColumn"] { min-width: 0 !important; width: auto !important; }
div[data-testid="stColumn"]:nth-child(1), div[data-testid="stColumn"]:nth-child(3) { flex: 5 1 0 !important; }
div[data-testid="stColumn"]:nth-child(2) { flex: 2 1 0 !important; }
div[data-testid="stSelectbox"] label p { font-size: 16px; color: #3b424c; }
div[data-testid="stSelectbox"] .react-aria-ComboBox > [role="group"] { background: #fff; border: 1px solid #111418;
    border-radius: 2px; min-height: 44px; }
div[data-testid="stSelectbox"] .react-aria-ComboBox > [role="group"]:focus-within { outline: 2px solid #111418; outline-offset: 2px; }
div[data-testid="stSelectbox"] input { font-size: 17px !important; color: #111418; }
.credit { margin: 40px 0 0; font-size: 14px; color: #3b424c; }
.credit a { color: inherit; text-underline-offset: 2px; }
@media (max-width: 640px) {
  .block-container { padding: 28px 16px 32px !important; }
  div[data-testid="stHorizontalBlock"] { gap: 12px !important; }
  div[data-testid="stColumn"]:nth-child(2) { display: none !important; }
  div[data-testid="stColumn"]:nth-child(1), div[data-testid="stColumn"]:nth-child(3) { flex: 1 1 0 !important; }
  .sheet-head p { font-size: 16px; }
  div[data-testid="stSelectbox"] input { font-size: 15px !important; }
}
</style>"""
st.markdown(PAGE_CSS, unsafe_allow_html=True)

st.markdown(
    '<div class="sheet-head"><h1>Fighterprints</h1>'
    "<p>Pick two UFC fighters. Each career is drawn as a fingerprint, and the number shows how alike their fighting styles are.</p></div>",
    unsafe_allow_html=True,
)


def render() -> None:
    if not query(has_data):
        st.info(
            "No fighter data yet. Run the pipeline first: open Dagster at http://localhost:3000, "
            "materialize all assets, then refresh this page."
        )
        st.stop()

    fighters = query(list_fighters)
    ids = [fid for fid, _ in fighters]
    labels = dict(fighters)
    default_a, default_b = query(default_pair)

    left, _, right = st.columns([5, 2, 5])
    a = left.selectbox("Fighter A", ids, index=ids.index(default_a), format_func=labels.get)
    b = right.selectbox("Fighter B", ids, index=ids.index(default_b), format_func=labels.get)

    show_prints(query(print_payload, a), query(print_payload, b), query(style_breakdown, a, b))


try:
    render()
except DatabaseUnavailable:
    st.error("The database is unavailable right now. Please try again in a moment.")
    st.stop()

st.markdown(
    '<p class="credit">Data from UFCStats via '
    '<a href="https://github.com/Greco1899/scrape_ufc_stats">Greco1899/scrape_ufc_stats</a>'
    " (GPL-3.0)</p>",
    unsafe_allow_html=True,
)
