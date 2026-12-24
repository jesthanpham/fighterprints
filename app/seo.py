"""What search engines and link previews see before any JavaScript runs.

Streamlit serves its own index.html, titled "Streamlit", and st.set_page_config only changes the title
in the browser. So the Docker build runs `python -m app.seo`, which rewrites that file inside the image.
"""

import re
from html import escape
from pathlib import Path

TITLE = "Fighterprints: UFC careers drawn as fingerprints"
DESCRIPTION = (
    "Pick two UFC fighters. Each career is drawn as a fingerprint, "
    "and a score shows how alike their fighting styles are."
)
URL = "https://fighterprints.benzpham.com/"

# To hide the site from search engines, add this line to HEAD: <meta name="robots" content="noindex" />
HEAD = f"""<title>{escape(TITLE)}</title>
    <meta name="description" content="{escape(DESCRIPTION)}" />
    <link rel="canonical" href="{URL}" />
    <meta property="og:type" content="website" />
    <meta property="og:site_name" content="Fighterprints" />
    <meta property="og:title" content="{escape(TITLE)}" />
    <meta property="og:description" content="{escape(DESCRIPTION)}" />
    <meta property="og:url" content="{URL}" />
    <meta name="twitter:card" content="summary" />"""

NOSCRIPT = f"""<noscript>
      <h1>Fighterprints</h1>
      <p>{escape(DESCRIPTION)}</p>
      <p>This page needs JavaScript. Built by <a href="https://benzpham.com">Benz Pham</a>.</p>
    </noscript>"""


def rewrite(html: str) -> str:
    """Streamlit's index.html with our head tags and fallback text. Fails if Streamlit changed its layout."""
    title = r"<title>Streamlit</title>|" + re.escape(HEAD)  # already rewritten is fine too
    for pattern, new in ((title, HEAD), (r"<noscript>.*?</noscript>", NOSCRIPT)):
        html, count = re.subn(pattern, lambda _, new=new: new, html, flags=re.DOTALL)
        if count != 1:
            raise ValueError(f"expected one {pattern} in Streamlit's index.html, found {count}")
    return html


def main() -> None:
    import streamlit

    index = Path(streamlit.__file__).parent / "static" / "index.html"
    index.write_text(rewrite(index.read_text(encoding="utf-8")), encoding="utf-8")


if __name__ == "__main__":
    main()
