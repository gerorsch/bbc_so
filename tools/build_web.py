"""Monta a versão web do SimOS em _site/ (publicada no GitHub Pages).

    python tools/build_web.py                 # gera _site/
    python -m http.server -d _site 8000       # testa em http://localhost:8000

_site/ = web/ (página + terminal) + simos.zip (código Python e roteiros,
descompactado pelo Pyodide no navegador) + demos.json (lista de roteiros).
"""

import json
import pathlib
import re
import shutil
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "_site"
PY_FILES = ["main.py", "webapp.py"]
PACKAGES = ["simos", "demos"]


def demo_entries() -> list[dict]:
    entries = []
    for path in sorted((ROOT / "demos").glob("*.txt")):
        first = path.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
        stage = path.stem.split("_")[0].replace("etapa", "Etapa ")
        topic = re.sub(r"^Etapa \d+\s*[—-]\s*", "", first)
        topic = topic if len(topic) <= 60 else topic[:57].rstrip() + "…"
        entries.append({"file": path.name, "label": f"{stage} — {topic}", "title": first})
    return entries


def main() -> int:
    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(ROOT / "web", OUT)
    with zipfile.ZipFile(OUT / "simos.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for name in PY_FILES:
            z.write(ROOT / name, name)
        for pkg in PACKAGES:
            for path in sorted((ROOT / pkg).rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                    z.write(path, path.relative_to(ROOT).as_posix())
    (OUT / "demos.json").write_text(json.dumps(demo_entries(), ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / ".nojekyll").touch()
    size = (OUT / "simos.zip").stat().st_size
    print(f"_site/ pronto: simos.zip com {size // 1024} KB, {len(demo_entries())} roteiros")
    return 0


if __name__ == "__main__":
    sys.exit(main())
