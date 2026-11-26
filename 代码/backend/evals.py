"""评测入口：`python -m backend.evals <产物目录> [--baseline auto] [--judge N]`。

实现在 `lectio.evals`，这里只负责把 `src/` 加进 sys.path。
"""

from __future__ import annotations

import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")      # type: ignore[union-attr]
    except Exception:
        pass

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from lectio.evals import main              # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
