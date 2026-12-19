"""Собирает версию для GitHub Pages в папку docs/ (Python выполняется в браузере через Pyodide).

Запуск:  python3 tools/build_pages.py
"""
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP, OUT = os.path.join(ROOT, "app"), os.path.join(ROOT, "docs")
PYODIDE = "https://cdn.jsdelivr.net/pyodide/v0.26.4/full/pyodide.js"

shutil.rmtree(OUT, ignore_errors=True)
os.makedirs(os.path.join(OUT, "py"))
for f in ("db.py", "logic.py", "importer.py", "xlsx_writer.py", "server.py", "demo.py"):
    shutil.copy(os.path.join(APP, f), os.path.join(OUT, "py", f))
for f in ("app.js", "style.css", "pwa.js", "sw.js", "manifest.webmanifest"):
    shutil.copy(os.path.join(APP, "static", f), os.path.join(OUT, f))
shutil.copytree(os.path.join(APP, "static", "icons"), os.path.join(OUT, "icons"))
sw = open(os.path.join(OUT, "sw.js"), encoding="utf-8").read()
extra = ", ".join(repr(x) for x in ["bridge.js"] + ["py/" + f for f in sorted(os.listdir(os.path.join(OUT, "py")))])
sw = sw.replace("const SHELL = [", "const SHELL = [" + extra.replace("'", "'") + ", ", 1)
assert "bridge.js" in sw
open(os.path.join(OUT, "sw.js"), "w", encoding="utf-8").write(sw)
shutil.copy(os.path.join(ROOT, "pages", "bridge.js"), os.path.join(OUT, "bridge.js"))
html = open(os.path.join(APP, "static", "index.html"), encoding="utf-8").read()
html = html.replace('href="/style.css"', 'href="style.css"')
html = html.replace('<script src="/app.js"></script>',
                    f'<script src="{PYODIDE}"></script>\n<script src="bridge.js"></script>\n<script src="app.js"></script>')
assert "bridge.js" in html and 'href="style.css"' in html
open(os.path.join(OUT, "index.html"), "w", encoding="utf-8").write(html)
open(os.path.join(OUT, ".nojekyll"), "w").close()
print("Готово:", sorted(os.listdir(OUT)))
