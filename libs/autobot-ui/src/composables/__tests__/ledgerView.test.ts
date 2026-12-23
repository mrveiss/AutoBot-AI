// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Shared ledger-view logic (#18681): tab keyboard handling, ask-state machine, label builder.

import { describe, it, expect, vi } from 'vitest'
import { nextTick, ref } from 'vue'
import { useRovingTabs, readableCount } from '../useRovingTabs'
import { useLedgerAsk, ledgerAskKey } from '../useLedgerAsk'
import { buildLedgerStateLabels } from '../ledgerStateLabels'

const key = (k: string) => ({ key: k, preventDefault: vi.fn() }) as unknown as KeyboardEvent
const TABS = [{ id: 'a' }, { id: 'b' }, { id: 'c' }]

describe('useRovingTabs', () => {
  it('wraps arrows and jumps with Home/End, focusing the new tab', async () => {
    const active = ref('a')
    const { tabEls, onTabKey } = useRovingTabs(ref(TABS), active)
    const focus = vi.fn()
    tabEls.value = [{ focus: vi.fn() }, { focus: vi.fn() }, { focus }] as unknown as HTMLButtonElement[]
    onTabKey(key('ArrowLeft'), 0)
    await nextTick()
    expect(active.value).toBe('c')
    expect(focus).toHaveBeenCalled()
    onTabKey(key('ArrowRight'), 2)
    expect(active.value).toBe('a')
    onTabKey(key('End'), 0)
    expect(active.value).toBe('c')
    onTabKey(key('Home'), 2)
    expect(active.value).toBe('a')
  })

  it('ignores other keys without preventing default', () => {
    const active = ref('b')
    const { onTabKey } = useRovingTabs(ref(TABS), active)
    const event = key('x')
    onTabKey(event, 1)
    expect(active.value).toBe('b')
    expect(event.preventDefault).not.toHaveBeenCalled()
  })

  it('counts only a readable section', () => {
    expect(readableCount({ state: 'ready', rows: [1, 2] })).toBe(' (2)')
    expect(readableCount({ state: 'unavailable', rows: [] })).toBe('')
  })
})

describe('useLedgerAsk', () => {
  it('goes sending -> outcome per holder and maps the text key', async () => {
    const send = vi.fn().mockResolvedValue({ state: 'too-soon' })
    const { asks, ask, askText } = useLedgerAsk(send, (k) => k, 'p.ledger')
    const pending = ask('s', 't')
    expect(asks[ledgerAskKey('s', 't')]).toBe('sending')
    await pending
    expect(asks[ledgerAskKey('s', 't')]).toBe('too-soon')
    expect(askText('too-soon')).toBe('p.ledger.askState.tooSoon')
    expect(askText(undefined)).toBe('')
  })
})

describe('buildLedgerStateLabels', () => {
  it('builds every label under the prefix', () => {
    const labels = buildLedgerStateLabels((k, p) => (p ? `${k}:${p.source}` : k), 'x')
    expect(labels.loading).toBe('x.state.loading')
    expect(labels.errorTitle).toBe('x.state.errorTitle')
    expect(labels.unavailableBody('redis')).toBe('x.state.unavailableBody:redis')
  })
})
