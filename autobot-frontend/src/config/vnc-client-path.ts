// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Leaf home of the noVNC client path (#23392). vnc-client.ts imports ssot-config, so ssot-config
 * cannot import vnc-client without a cycle; both take the value from here. Consumers other than
 * ssot-config import it from '@/config/vnc-client', which re-exports it.
 */

import { getEnvRootPath } from '@autobot/ui'

/** Path of the noVNC client page on a websockify host. */
export const VNC_CLIENT_PATH: string = getEnvRootPath(import.meta.env, 'VITE_VNC_CLIENT_PATH', '/vnc.html')
