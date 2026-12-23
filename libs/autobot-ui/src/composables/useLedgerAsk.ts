// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * @autobot/ui — the "Ask holder to release" state machine, once for both ledger views (#18681).
 *
 * One request per holder, its outcome announced; asking never releases anything.
 * The app supplies its transport (`send`) and its i18n prefix.
 */

import { reactive } from 'vue'
import type { LedgerAskOutcome } from '../utils/ledger'

export type LedgerAskState = LedgerAskOutcome['state'] | 'sending'

const ASK_TEXT_KEY: Record<LedgerAskState, string> = {
  sending: 'sending', sent: 'sent', 'too-soon': 'tooSoon', 'not-found': 'notFound', unavailable: 'unavailable', error: 'error',
}

export const ledgerAskKey = (scope: string, taskId: string): string => `${scope}\u0000${taskId}`

export function useLedgerAsk(
  send: (scope: string, holderTaskId: string) => Promise<LedgerAskOutcome>,
  translate: (key: string) => string,
  keyPrefix: string,
) {
  const asks = reactive<Record<string, LedgerAskState>>({})

  async function ask(scope: string, holderTaskId: string): Promise<void> {
    const key = ledgerAskKey(scope, holderTaskId)
    asks[key] = 'sending'
    asks[key] = (await send(scope, holderTaskId)).state
  }

  function askText(state: LedgerAskState | undefined): string {
    return state ? translate(`${keyPrefix}.askState.${ASK_TEXT_KEY[state]}`) : ''
  }

  return { asks, ask, askText }
}
