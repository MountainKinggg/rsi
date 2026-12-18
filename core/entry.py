"""Runs inside the sandbox: load one harness, solve one task, print the result.

usage: python -I -S entry.py <harness_dir>      (task JSON on stdin)
"""

import importlib.util
import json
import sys
import traceback
from pathlib import Path

MARK = "@@RSI_RESULT@@ "


def main():
    harness_dir = Path(sys.argv[1]).resolve()
    sys.path.insert(0, str(Path(__file__).resolve().parent))  # for `import hlib`
    sys.path.insert(0, str(harness_dir))  # for the harness's own modules
    task = json.loads(sys.stdin.read())
    out = {"result": None, "error": None}
    try:
        import hlib

        spec = importlib.util.spec_from_file_location("harness", harness_dir / "harness.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        out["result"] = mod.solve(task, hlib.LLM())
    except BaseException as e:  # a broken harness must not take the evaluation down
        out["error"] = f"{type(e).__name__}: {e}\n" + traceback.format_exc()[-3000:]
    print(MARK + json.dumps(out, default=str), flush=True)


if __name__ == "__main__":
    main()
