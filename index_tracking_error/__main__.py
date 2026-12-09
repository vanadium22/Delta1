from pathlib import Path
import sys

if sys.stdout is None or sys.stderr is None:
    runtime = Path(__file__).resolve().parent / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    log = (runtime / "serve.log").open("a", encoding="utf8", buffering=1)
    sys.stdout = sys.stderr = log

from . import app  # noqa: E402

app.main()
