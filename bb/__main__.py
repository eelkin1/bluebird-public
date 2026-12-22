"""`python -m bb ...` is the same as `bb ...`, with the per-command time limit (bb/deadline.py)."""

import os
import sys
import threading

from bb import deadline
from bb.cli import main

_timer = deadline.arm(sys.argv[1:])
_code = main()
if _timer is not None:
    _timer.cancel()
    # A command that stopped its own fetching at a limit (bb ens) can leave worker threads still
    # waiting on the network; don't let them hold the process open after the answer is out.
    if any(t is not threading.main_thread() and t.is_alive() and not t.daemon for t in threading.enumerate()):
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(_code or 0)
raise SystemExit(_code)
