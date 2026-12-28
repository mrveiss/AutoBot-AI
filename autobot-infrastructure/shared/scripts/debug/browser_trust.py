# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How the debug browser comes to trust the deployment's own certificate authority (#23856)."""

import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Optional

from autobot_shared.ssot_config import config  # frontend_analysis_lib puts the repository root on sys.path

logger = logging.getLogger(__name__)


def deployment_ca() -> Optional[Path]:
    """The CA that signs the deployment's certificates, if this machine has it."""
    candidates = [Path(config.misc.tls_ca_path)] if config.misc.tls_ca_path else []
    return next((ca for ca in [*candidates, config.tls.ca_cert_path] if ca.is_file()), None)


def browser_environment(home: str, ca: Optional[Path]) -> Dict[str, str]:
    """The browser's environment, with a home of its own where only ``ca`` is trusted in addition to the usual CAs.

    Chromium on Linux takes extra CAs from the certificate database in its home directory. The user's own database
    is left alone. Without a CA or without ``certutil`` the normal checks apply, and an unknown CA is reported.
    """
    env = dict(os.environ)
    certutil = shutil.which("certutil")
    if not ca or not certutil:
        logger.warning("The browser is not told of a deployment CA: %s", "no certutil" if ca else "no CA file here")
        return env
    database = Path(home) / ".pki" / "nssdb"
    database.mkdir(parents=True)
    store = ["-d", f"sql:{database}"]
    subprocess.run([certutil, *store, "-N", "--empty-password"], check=True, timeout=30)  # noqa: S603
    trust = ["-A", "-n", "deployment-ca", "-t", "C,,", "-i", str(ca)]
    subprocess.run([certutil, *store, *trust], check=True, timeout=30)  # noqa: S603
    env.setdefault("XAUTHORITY", str(Path.home() / ".Xauthority"))  # the visible browser still needs the display
    return {**env, "HOME": home}
