// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #20519: a company's agent list, for views whose own reply carries only an agent's id
// (ledger, costs, notices). Names come from `agentLabelMap`, whether an agent can run from
// the server's `can_run`. Until the list has been read, an id is shown as it is: nothing
// is said to be missing before there is a list it could be missing from.

import { computed, ref, watch, type Ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useApiClient } from '@/plugins/api'
import { agentLabelMap, agentOptionText, type LabelledAgent } from '@/composables/llc/agentLabels'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useAgentRoster')

/** A row of `GET /api/llc/agents`. `id` is the slug, `org_node_id` the assignee key. */
export interface RosterRow extends LabelledAgent {
  org_node_id?: string | null
}

/**
 * The company's agents. `companyId` omitted means the caller's own company (org context);
 * an empty string means no company is chosen yet, so nothing is read.
 */
export function useAgentRoster(companyId?: Readonly<Ref<string>>) {
  const { t } = useI18n()
  const api = useApiClient()
  const rows = ref<RosterRow[]>([])
  const loaded = ref(false)
  let latest = 0
  let newest: Promise<boolean> = Promise.resolve(false)

  const labels = computed(() => agentLabelMap(rows.value))
  const byId = computed(() => {
    const map = new Map<string, RosterRow>()
    for (const row of rows.value) {
      map.set(row.id, row)
      if (row.org_node_id) map.set(row.org_node_id, row)
    }
    return map
  })

  /** Read the list again. Resolves, for every caller, when the newest read has; false if that one failed. */
  function load(): Promise<boolean> {
    newest = read(++latest)
    return newest
  }

  async function read(mine: number): Promise<boolean> {
    const company = companyId?.value
    if (company === '') return false
    try {
      const query = company ? `?company_id=${company}` : ''
      const reply = await api.get<RosterRow[]>(`/api/llc/agents${query}`)
      if (mine !== latest) return newest
      if (!Array.isArray(reply)) throw new Error('agent list reply is not a list')
      rows.value = reply.filter((r) => typeof r?.id === 'string' && typeof r.name === 'string')
      loaded.value = true
      return true
    } catch (err) {
      if (mine !== latest) return newest
      // The rows of an earlier read of this company stay; a company switch has already cleared them.
      logger.warn('Agent list fetch failed', err)
      return false
    }
  }

  watch(
    () => companyId?.value,
    () => {
      rows.value = []
      loaded.value = false
      void load()
    },
    { immediate: true },
  )

  /** The agent behind a slug or node id; an unknown id stands in for its own name. */
  function agent(id: string): LabelledAgent {
    return byId.value.get(id) ?? { id, name: id }
  }

  function knows(id: string): boolean {
    return byId.value.has(id)
  }

  /** The agent's name as a person reads it; an id no listed agent has is shown and said to be so. */
  function label(id: string): string {
    const row = byId.value.get(id)
    if (row) return labels.value.get(row.id) ?? row.name
    return loaded.value ? t('llc.agent.notListed', { id }) : id
  }

  /** `label`, marked when the server says the agent cannot run. */
  function optionText(id: string): string {
    const row = byId.value.get(id)
    return row ? agentOptionText(row, labels.value, t('llc.agent.cannotRun')) : label(id)
  }

  return { loaded, load, agent, knows, label, optionText }
}
