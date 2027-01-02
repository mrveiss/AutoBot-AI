# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Log forwarding to destinations an administrator set up (#24415).

``service`` holds ``LogForwarder``; ``destination_config`` what a destination is; ``http_destinations`` and
``socket_destinations`` the transports; ``worker`` the queue of one destination; ``sources`` what is read;
``store`` the saved file; ``cli`` the command line.
"""
