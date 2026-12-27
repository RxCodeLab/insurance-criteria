import re
import shutil
from pathlib import Path


ASSETS = Path(__file__).resolve().parent / "assets"
SITE_FILES = Path(__file__).resolve().parent / "static"
OG_IMAGE = "og.png"
TABLE_SCRIPT = "table-view.js"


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
               "<button>검색</button></form><script>document.querySelector('.page-search').addEventListener('submit',event=>{"
               "const value=new URLSearchParams(location.search).get('date');if(!value)return;"
               "const date=event.target.elements.date??event.target.appendChild(document.createElement('input'));"
               "date.type='hidden';date.name='date';date.value=value})</script>")


def search_form(root: str = "../") -> str:
    return SEARCH_FORM.replace("../__UP__", root)


def compact_css(name: str) -> str:
    return "".join((ASSETS / name).read_text(encoding="utf-8").splitlines())


def copy_static_files(site_files: Path, *, public: Path) -> None:
    for path, source in static_files(site_files):
        target = public / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def static_files(site_files: Path):
    if (ASSETS / OG_IMAGE).is_file():
        yield OG_IMAGE, ASSETS / OG_IMAGE
    yield TABLE_SCRIPT, ASSETS / TABLE_SCRIPT
    for source in site_files.rglob("*"):
        if source.is_file() and source.name != "README.txt":
            yield source.relative_to(site_files).as_posix(), source


def inline_script(text: str) -> str:
    """The page carries the script itself, so notes, indentation and line breaks that end nothing stay out of it.

    No string or template spans lines, and no line of code carries a note after it (tests/test_site_pages.py).
    """
    code = "\n".join(line for line in map(str.strip, text.splitlines()) if line and not line.startswith("//"))
    return re.sub(r"\n(?=[}\])])", "", re.sub(r"(?<=[{;,(\[])\n", "", code))


def search_script() -> str:
    files = (ASSETS / "search-ui" / "order.txt").read_text(encoding="utf-8").splitlines()
    return inline_script("".join((ASSETS / name).read_text(encoding="utf-8") for name in files))
