// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The default SSH port, defined once for both GUIs. Pure constant: no imports,
// no load-time side effects, so any test can import it without mocking config.

/**
 * Port `sshd` listens on when a host row names none; mirrors `DEFAULT_SSH_PORT`
 * in `autobot_shared/ssot_ssh.py` (#22391).
 */
export const DEFAULT_SSH_PORT = 22
