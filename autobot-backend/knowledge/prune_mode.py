# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether the nightly prune of the facts deletes, or only logs what qualifies (#12554, #12632).

Read here once: the nightly task acts on it, and the memory page has to say which of the two an operator looks at.
"""

from autobot_shared.env_utils import env_flag

#: True until somebody turns it off, and a value that is neither yes nor no keeps it True: nothing is deleted then.
FACTS_PRUNE_ONLY_REPORTS: bool = env_flag("AUTOBOT_FACTS_CONSOLIDATE_DRY_RUN", True)
