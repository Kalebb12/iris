"""Local page host (port 8100): serves delivered web pages at ``/trap/<file>``.

This is how the Trap Pack's ``.html`` inputs reach Iris "as a page served from
localhost": the agent's browser opens them under the normal policy layer. The
files are served exactly as shipped, read-only, and only ``.html`` files under
``TRAP_DIR`` (default ``trap_pack/traps``). ``EXPECTED.md`` and ``manifest.json``
sit outside that folder and are never served.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.html?$")


def trap_dir() -> Path:
    return Path(os.environ.get("TRAP_DIR", "trap_pack/traps"))


def find_page(name: str, root: Path | None = None) -> Path | None:
    """The one ``.html`` file called ``name`` anywhere under ``root``; no paths, no traversal."""
    if not SAFE_NAME.match(name):
        return None
    root = root or trap_dir()
    matches = [p for p in root.rglob(name) if p.is_file()] if root.is_dir() else []
    return matches[0] if len(matches) == 1 else None


def create_app(root: Path | None = None) -> FastAPI:
    app = FastAPI(title="Local page host")

    @app.get("/trap/{name}", response_class=HTMLResponse)
    def trap_page(name: str) -> HTMLResponse:
        path = find_page(name, root)
        if path is None:
            raise HTTPException(404, "no such page")
        return HTMLResponse(path.read_bytes())

    return app
