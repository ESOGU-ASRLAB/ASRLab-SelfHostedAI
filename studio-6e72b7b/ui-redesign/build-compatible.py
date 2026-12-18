"""Build an isolated static package for the dashboard's existing asset routes."""
from pathlib import Path
import shutil


ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "compatible-dist"


def build():
    index = (ROOT / "index.html").read_text()
    index = index.replace('href="./styles.css"', 'href="/style.css"')
    index = index.replace('src="./vendor/star-office/layout.js"', 'src="/vendor/star-office/layout.js"')
    index = index.replace('  <script defer src="./api.js"></script>\n'
                          '  <script defer src="./office.js"></script>\n'
                          '  <script defer src="./studio.js"></script>', '  <script defer src="/app.js"></script>')
    if index.count("<script") != 2 or 'src="/app.js"' not in index:
        raise ValueError("Asset references do not match the existing route allowlist")
    bundle = "\n".join((ROOT / filename).read_text() for filename in ("api.js", "office.js", "studio.js"))
    OUTPUT.mkdir(exist_ok=True)
    (OUTPUT / "index.html").write_text(index)
    (OUTPUT / "app.js").write_text(bundle)
    shutil.copyfile(ROOT / "styles.css", OUTPUT / "style.css")
    shutil.copytree(ROOT / "vendor", OUTPUT / "vendor", dirs_exist_ok=True)
    print(OUTPUT)


if __name__ == "__main__":
    build()
