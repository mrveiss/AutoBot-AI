// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Defaults of the chat visual browser panel (#22150): start page and viewport size.
 * Env-backed so a deployment sets them; nothing is a literal at the call site.
 */

import { getEnvPositiveInt } from '@autobot/ui'

/** Page the panel offers before the user types an address; empty means the user types one (Go does nothing until then). */
export const BROWSER_DEFAULT_URL: string = import.meta.env.VITE_BROWSER_DEFAULT_URL || ''

/** Viewport the panel assumes until the browser worker reports its own (px). */
export const BROWSER_VIEWPORT_WIDTH: number = getEnvPositiveInt(import.meta.env, 'VITE_BROWSER_VIEWPORT_WIDTH', 1280)
export const BROWSER_VIEWPORT_HEIGHT: number = getEnvPositiveInt(import.meta.env, 'VITE_BROWSER_VIEWPORT_HEIGHT', 720)
