// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { ref } from 'vue'
import { ownValue } from '@autobot/ui'

/**
 * Names being typed into a list whose rows are replaced by every answer from the server.
 * A row shows its draft until that name has been saved, so an answer to one row never resets another.
 */
export function useNameDrafts() {
  const drafts = ref<Record<number, string>>({})

  const shownName = (id: number, saved: string) => ownValue(drafts.value, id, saved)

  function typeName(id: number, event: Event) {
    drafts.value[id] = (event.target as HTMLInputElement).value
  }

  /** `save` answers whether it worked; a draft that was not saved stays in its row. */
  async function commitName(id: number, saved: string, event: Event, save: (name: string) => Promise<boolean>) {
    typeName(id, event)
    const typed = drafts.value[id]
    const name = typed.trim()
    const done = !name || name === saved || (await save(name))
    if (done && drafts.value[id] === typed) delete drafts.value[id]
  }

  return { shownName, typeName, commitName }
}
