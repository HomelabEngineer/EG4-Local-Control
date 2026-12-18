"""The UI scripts share one global scope: make sure they load together (catches duplicate names)."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_scripts_load_together(tmp_path):
    order = re.findall(r'<script src="/static/([\w.]+\.js)"', (STATIC / "index.html").read_text())
    assert order, "no scripts found in index.html"
    joined = tmp_path / "all.js"
    joined.write_text("\n;\n".join((STATIC / f).read_text() for f in order))
    r = subprocess.run(["node", "-e", f"new Function(require('fs').readFileSync({str(joined)!r},'utf8'))"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
