"""Wrap a command in a macOS sandbox (sandbox-exec).

Inside: no network except the local gateway port, no reads under the home
directory or temp folders except the paths listed, no writes except `write`.
So harness code (which the improver model writes) cannot read reference
answers, the API key, experiment history, or anything else on the machine.
A missing sandbox fails closed. No provider credentials are inherited by task code.
"""

import shutil
import sys
from pathlib import Path

HAVE_SANDBOX = shutil.which("sandbox-exec") is not None


def _q(p):
    return '"' + str(Path(p).resolve()).replace('"', '\\"') + '"'


def wrap(cmd, port, read=(), write=()):
    if not HAVE_SANDBOX:
        raise RuntimeError("This benchmark requires macOS sandbox-exec")
    read = list(read) + [sys.base_prefix] + list(write)
    rules = [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        '(deny file-read-data (subpath "/Users") (subpath "/private/tmp") (subpath "/private/var/folders") (subpath "/Volumes"))',
        "(allow file-read-data " + " ".join(f"(subpath {_q(p)})" for p in read) + ")",
        "(deny file-write*)",
        '(allow file-write* (literal "/dev/null") (literal "/dev/tty") (literal "/dev/dtracehelper")'
        + "".join(f" (subpath {_q(p)})" for p in write)
        + ")",
    ]
    if port is not None:
        rules.append(f'(allow network* (remote ip "localhost:{port}"))')
    return ["sandbox-exec", "-p", "\n".join(rules)] + list(cmd)
