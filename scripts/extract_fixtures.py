"""Run the extractor over fixtures/emails and print one line per file.

    IRIS_LLM_RECORD=1 python scripts/extract_fixtures.py   # real model, save replays
    IRIS_LLM_PROVIDER=replay python scripts/extract_fixtures.py   # $0, from replays
"""

import asyncio
import sys
from pathlib import Path

from iris.extractor import extract_bytes
from iris.llm import LLM


async def main(folder: str = "fixtures/emails") -> int:
    llm = LLM()
    print(f"provider={llm.provider} model={llm.model_for('extractor')}")
    for f in sorted(Path(folder).glob("*.eml")):
        r = await extract_bytes("email", f.read_bytes(), str(f), llm)
        sig = ",".join(s.code for s in r.signals) or "-"
        if r.outcome == "candidate":
            body = f"{r.kind:<25} merchant={r.merchant} end={r.trial_end} {r.price} {r.currency} auth={r.auth_result}"
        else:
            body = f"{r.outcome:<25} {getattr(r, 'category', '') or getattr(r, 'reason', '')}"
        print(f"{f.name:<36} {'PHISH ' if r.suspected_phishing else 'ok    '}{body}  [{sig}]")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(*sys.argv[1:])))
