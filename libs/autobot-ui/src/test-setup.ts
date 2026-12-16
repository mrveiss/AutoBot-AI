// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Shared per-test reset for the @autobot/ui suite (#22026). Tests mount components with
// `attachTo: document.body` and some leave their DOM, focus and fake timers behind; the next test in
// the same worker then starts from that state. Reset it after every test so order and load cannot
// matter. Emptying the body also drops document.activeElement back to <body>. Files that opt into
// `@vitest-environment node` (vite-resolve.test.ts) have no document, so the DOM reset is skipped there.
import { afterEach, vi } from 'vitest'

afterEach(() => {
  vi.useRealTimers()
  if (typeof document !== 'undefined') document.body.replaceChildren()
})
