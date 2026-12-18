"""Fighterprints: pick two fighters, see their prints and how similar they are."""

import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # so "app" and "ufc" import when run by streamlit

from app.conn import DatabaseUnavailable, query
from app.data import default_pair, has_data, list_fighters, print_payload, style_breakdown
from app.render import show_prints

st.set_page_config(
    page_title="Fighterprints",
    page_icon=str(Path(__file__).parent / "static" / "favicon.png"),
    layout="wide",
)

# Hide Streamlit's own header, toolbar and footer so the page looks like a finished site.
st.markdown(
    """<style>
    header[data-testid="stHeader"], div[data-testid="stToolbar"], div[data-testid="stDecoration"],
    div[data-testid="stStatusWidget"], #MainMenu, footer { display: none !important; }
    .block-container { padding-top: 2.5rem !important; max-width: 1180px !important; }
    </style>""",
    unsafe_allow_html=True,
)


st.title("Fighterprints")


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

    left, right = st.columns(2)
    a = left.selectbox("Fighter A", ids, index=ids.index(default_a), format_func=labels.get)
    b = right.selectbox("Fighter B", ids, index=ids.index(default_b), format_func=labels.get)

    show_prints(query(print_payload, a), query(print_payload, b), query(style_breakdown, a, b))


try:
    render()
except DatabaseUnavailable:
    st.error("The database is unavailable right now. Please try again in a moment.")
    st.stop()

st.markdown(
    '<p style="text-align:center; color:#8a857b; font-size:12px; margin-top:2rem;">'
    'Data from UFCStats via '
    '<a href="https://github.com/Greco1899/scrape_ufc_stats" style="color:inherit;">Greco1899/scrape_ufc_stats</a>'
    ' (GPL-3.0)</p>',
    unsafe_allow_html=True,
)
