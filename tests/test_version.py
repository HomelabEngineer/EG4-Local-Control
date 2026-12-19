"""One version everywhere: app/__init__.py is the source; the Dockerfile, changelog and Unraid
template must match it. Bump all four together for each release."""
import re
from pathlib import Path

from app import __version__

ROOT = Path(__file__).resolve().parent.parent


def test_version_is_consistent():
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__)
    docker = re.search(r"^ARG VERSION=(\S+)", (ROOT / "Dockerfile").read_text(), re.M).group(1)
    changelog = re.search(r"^## (\d+\.\d+\.\d+)", (ROOT / "CHANGELOG.md").read_text(), re.M).group(1)
    template = re.search(r"<Changes>\s*### (\d+\.\d+\.\d+)", (ROOT / "unraid-template.xml").read_text()).group(1)
    assert docker == changelog == template == __version__, (
        f"app {__version__}, Dockerfile {docker}, CHANGELOG {changelog}, unraid-template {template}")


def test_version_is_served():
    from fastapi.testclient import TestClient

    from app import main as M

    with TestClient(M.app) as c:
        assert c.get("/api/auth").json()["version"] == __version__
