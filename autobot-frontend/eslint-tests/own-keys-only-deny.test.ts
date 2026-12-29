// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Fixture for the own-key rule (#21933): every line marked EXPECT-ERROR must be reported. See README.md.

/* eslint-disable */

const labels: Record<string, string> = { ok: 'OK' }
declare const row: { key: string }
declare const name: string

// EXPECT-ERROR: a member expression as the key
const a = row.key in labels

// EXPECT-ERROR: a plain variable
const d = name in labels ? labels[name] : name

// EXPECT-ERROR: negated
const b = !(name in labels)

// EXPECT-ERROR: a template string
const c = `${name}.title` in labels

export { a, b, c, d }
