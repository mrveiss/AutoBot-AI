// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Fixture for the own-key rule (#21933): nothing here may be reported by it. See README.md.

const labels: Record<string, string> = { ok: 'OK' }
declare const name: string
declare const failure: unknown

// The own-property check.
const known = Object.hasOwn(labels, name)

// A literal key narrows a type.
const hasCode = typeof failure === 'object' && failure !== null && 'code' in failure

// A loop is not a check.
for (const key in labels) labels[key] = ''

export { hasCode, known }
