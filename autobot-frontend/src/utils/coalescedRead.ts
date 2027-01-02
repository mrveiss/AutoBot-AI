// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * One read of a screen's state at a time (#24556).
 *
 * A `resync` can arrive on several channels, or again while the read it asked for is still running.
 * Calls made during a read ask for exactly one more read after it. A late answer for a former
 * company, board or session is the reader's to drop: only the reader knows which one it asked for.
 */
import { watch } from 'vue'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('coalescedRead')

export function coalescedRead(read: () => unknown): () => void {
  let running = false
  let again = false

  async function run(): Promise<void> {
    running = true
    do {
      again = false
      try {
        await read()
      } catch (err) {
        logger.warn('Reading the state again failed', err)
      }
    } while (again)
    running = false
  }

  return () => {
    if (running) again = true
    else void run()
  }
}

/** Resolves once *busy* is false: for a read that is asked for by an event and answered by a flag. */
export function whenIdle(busy: () => boolean): Promise<void> {
  return new Promise((done) => {
    if (!busy()) return done()
    const stop = watch(busy, (still) => {
      if (still) return
      stop()
      done()
    })
  })
}
