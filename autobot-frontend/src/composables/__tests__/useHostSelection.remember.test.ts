// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** "Remember this choice" keeps the host id only (#24472). */

import { describe, it, expect, beforeEach } from 'vitest'
import { useHostSelection } from '../useHostSelection'

const KEY = 'autobot_session_ssh_host'
const host = { id: 'h1', name: 'Box', host: 'box.example.test', ssh_port: 2222, username: 'alice' }

describe('useHostSelection remembered choice', () => {
  beforeEach(() => sessionStorage.clear())

  it('stores the id and nothing else about the host', async () => {
    const selection = useHostSelection()
    const answer = selection.requestHostSelection({ requestId: 'r1', allowAutoSelect: false })

    selection.handleHostSelected({ host, rememberChoice: true })
    await answer

    expect(sessionStorage.getItem(KEY)).toBe('h1')
    expect(JSON.stringify(sessionStorage)).not.toContain('alice')
  })
})
