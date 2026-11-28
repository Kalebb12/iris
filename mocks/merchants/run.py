"""Serve every mock merchant, each on its own port, in one process."""

from __future__ import annotations

import asyncio
import os

import uvicorn

from mocks.merchants import pages, streamco

# name -> (factory, port). FitBox, NewsDaily, CallNow join in Phase 3 (8102–8104).
# "pages" is not a merchant: it serves delivered web pages (the Trap Pack's .html) at /trap/<file>.
MERCHANTS = {"pages": (pages.create_app, 8100), "streamco": (streamco.create_app, 8101)}


async def main() -> None:
    host = os.environ.get("MOCK_HOST", "0.0.0.0")
    servers = [
        uvicorn.Server(uvicorn.Config(factory(), host=host, port=port, log_level="info"))
        for factory, port in MERCHANTS.values()
    ]
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    asyncio.run(main())
