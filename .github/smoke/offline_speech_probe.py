# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Runtime proof, run INSIDE the backend image, that the offline speech engine answers truthfully (#24150).

Fed on stdin by co-located-smoke.yml. It asks the backend's own engine class, not a copy of it.
Arguments: the expected answer (``available`` or ``not-available``), then optionally ``import-app`` to also import
the module the server is started from. One result line; exit 1 when the answer is not the expected one.
"""

import os
import sys

from services.offline_speech import get_offline_speech_engine


def main(expected: str, import_app: bool) -> int:
    answer = "available" if get_offline_speech_engine().available else "not-available"
    line = f"offline speech engine: {answer} (expected {expected})"
    if import_app:
        import main as app_module  # what uvicorn imports; an import error fails the step

        line += f"; app module imported, app is {type(app_module.app).__name__}"
    sys.stdout.write(line + "\n")
    return 0 if answer == expected else 1


if __name__ == "__main__":
    status = main(sys.argv[1], "import-app" in sys.argv[2:])
    sys.stdout.flush()
    os._exit(status)  # threads the app import started must not keep the probe alive
