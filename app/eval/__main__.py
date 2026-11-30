"""支持 ``python -m app.eval`` 直接运行。"""

from __future__ import annotations

import sys

from app.eval.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
