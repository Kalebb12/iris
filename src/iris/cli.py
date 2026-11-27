"""``iris`` command line: stop / resume / status / clock."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from .clock import SimClock, get_clock, parse_duration
from .killswitch import KillSwitch


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="iris")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("stop", help="engage the kill switch")
    s.add_argument("reason", nargs="*", default=["manual stop (cli)"])
    sub.add_parser("resume", help="release the kill switch")
    sub.add_parser("status", help="show kill switch and clock")

    c = sub.add_parser("clock", help="inspect or move the simulated clock")
    csub = c.add_subparsers(dest="clock_cmd", required=True)
    csub.add_parser("show")
    a = csub.add_parser("advance")
    a.add_argument("duration", help="e.g. 8d, 1d12h, 90m")
    st = csub.add_parser("set")
    st.add_argument("iso", help="ISO time with offset, e.g. 2026-12-10T09:00:00+01:00")
    csub.add_parser("reset")

    args = p.parse_args(argv)
    ks, clock = KillSwitch(), get_clock()

    if args.cmd == "stop":
        ks.engage(" ".join(args.reason))
        print(f"STOPPED: {ks.reason()}")
    elif args.cmd == "resume":
        ks.reset()
        print("kill switch released")
    elif args.cmd == "status":
        print(f"kill switch: {'ENGAGED — ' + ks.reason() if ks.engaged() else 'off'}")
        print(f"clock: {clock.now().isoformat()} ({'sim' if clock.simulated else 'real'})")
    elif args.cmd == "clock":
        if args.clock_cmd == "show":
            print(clock.now().isoformat())
            return 0
        if not isinstance(clock, SimClock):
            print("clock is real (IRIS_CLOCK=real); cannot move it", file=sys.stderr)
            return 2
        if args.clock_cmd == "advance":
            print(clock.advance(parse_duration(args.duration)).isoformat())
        elif args.clock_cmd == "set":
            print(clock.set(datetime.fromisoformat(args.iso)).isoformat())
        elif args.clock_cmd == "reset":
            clock.reset()
            print(clock.now().isoformat())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
