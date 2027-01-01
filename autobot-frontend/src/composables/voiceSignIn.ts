// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Which sign-in it is now, for what belongs to one: the voice connection and the voice list (#24543).

import { buildAuthenticatedWsSubprotocols } from '@/utils/buildAuthenticatedWsUrl'

/** The present sign-in, as what goes with a connection. */
export const signInNow = (): string => JSON.stringify(buildAuthenticatedWsSubprotocols() ?? null)
