import re
from hashlib import sha256
from pathlib import Path


ASSETS = Path(__file__).resolve().parent / "assets"
SITE_FILES = Path(__file__).resolve().parent / "static"
OG_IMAGE = "og.png"
TABLE_SCRIPT = "table-view.js"
DIFF_SCRIPT = "revision-diff.js"


def icon_links(root: str) -> str:
    return (f'<link rel="icon" href="{root}favicon.ico" sizes="any">'
            f'<link rel="icon" type="image/png" sizes="32x32" href="{root}favicon-32.png">'
            f'<link rel="apple-touch-icon" href="{root}apple-touch-icon.png">')


# Safari before 26.2 does not open a closed <details> when an address points inside it.
REVEAL_SCRIPT = ("<script>(()=>{const reveal=()=>{const target=document.getElementById(location.hash.slice(1)),"
                 "list=target?.closest('details:not([open])');if(!list)return;list.open=true;target.scrollIntoView()};"
                 "reveal();addEventListener('hashchange',reveal)})()</script>")


# A search started on a page of one criterion or drug keeps the date of that page.
SEARCH_FORM = ('<form class="page-search" role="search" action="../__UP__"><input name="q" type="search" required '
               'aria-label="급여기준 검색" placeholder="다른 급여기준 검색" enterkeyhint="search">'
               '<input name="date" type="hidden" disabled>'
               "<button>검색</button></form><script>document.querySelector('.page-search').addEventListener('submit',event=>{"
               "const date=event.target.elements.date;date.value=new URLSearchParams(location.search).get('date')??'';"
               "date.disabled=!date.value})</script>")


def search_form(root: str = "../") -> str:
    return SEARCH_FORM.replace("../__UP__", root)


def compact_css(name: str) -> str:
    return "".join((ASSETS / name).read_text(encoding="utf-8").splitlines())


def detail_css(tables: bool) -> str:
    """The styles that criterion and drug pages share; a page without a notice table leaves the table rules out."""
    site = compact_css("site.css")
    if not tables:
        start = site.index(".notice-table{")
        site = site[:start] + site[site.index("footer{", start):]
    return site + compact_css("notice.css") + compact_css("criterion.css")


def copy_static_files(site_files: Path, *, public: Path) -> None:
    for path, content in static_files(site_files):
        target = public / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def static_files(site_files: Path):
    if (ASSETS / OG_IMAGE).is_file():
        yield OG_IMAGE, (ASSETS / OG_IMAGE).read_bytes()
    yield TABLE_SCRIPT, (ASSETS / TABLE_SCRIPT).read_bytes()
    yield DIFF_SCRIPT, diff_script().encode()
    for source in site_files.rglob("*"):
        if source.is_file() and source.name != "README.txt":
            yield source.relative_to(site_files).as_posix(), source.read_bytes()


def inline_script(text: str) -> str:
    """The page carries the script itself, so notes, indentation and line breaks that end nothing stay out of it.

    No string or template spans lines, and no line of code carries a note after it (tests/test_site_pages.py).
    """
    code = "\n".join(line for line in map(str.strip, text.splitlines()) if line and not line.startswith("//"))
    return re.sub(r"\n(?=[}\])])", "", re.sub(r"(?<=[{;,(\[])\n", "", code))


def page_script(name: str) -> str:
    return inline_script((ASSETS / name).read_text(encoding="utf-8"))


def diff_script() -> str:
    return page_script("revision-diff-core.js") + "\n" + page_script("revision-diff.js")


def diff_link() -> str:
    """The comparison runs only when a reader opens it, so the pages share one file that does not hold up the text."""
    version = sha256(diff_script().encode()).hexdigest()[:12]
    return f'<script src="../{DIFF_SCRIPT}?v={version}" defer></script>'


def search_script() -> str:
    files = (ASSETS / "search-ui" / "order.txt").read_text(encoding="utf-8").splitlines()
    return inline_script("".join((ASSETS / name).read_text(encoding="utf-8") for name in files))
