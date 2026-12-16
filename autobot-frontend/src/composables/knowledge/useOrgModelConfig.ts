// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * useOrgModelConfig Composable (#21366, backend #4451)
 *
 * Read and save the organisation's preferred LLM provider, LLM model and embedding model
 * (`GET` and `PUT /api/knowledge_base/org-config`). Both calls go through the typed ApiClient, so the
 * paths and bodies are checked against the generated api.ts. `stored` is what the org persisted (null
 * when it never did); `effective` is that merged over the SSOT defaults, which is what the form shows
 * as placeholders. The PUT is admin-only; a refusal is surfaced verbatim in `error`.
 */

import { ref } from 'vue'
import apiClient from '@/utils/ApiClient'
import { extractApiErrorMessage } from '@/utils/errorExtract'
import { createLogger } from '@/utils/debugUtils'
import type { components } from '@/types/generated/api'

const logger = createLogger('useOrgModelConfig')

export type OrgModelConfig = components['schemas']['OrgKnowledgeConfigPayload']
export type OrgModelConfigResponse = components['schemas']['OrgKnowledgeConfigResponse']

export interface OrgModelForm {
  llm_provider: string
  llm_model: string
  embedding_model: string
}

/** An empty field means "no preference": the backend falls back to the SSOT default for it. */
export function toPayload(form: OrgModelForm): OrgModelConfig {
  const pick = (value: string): string | null => value.trim() || null
  return {
    llm_provider: pick(form.llm_provider),
    llm_model: pick(form.llm_model),
    embedding_model: pick(form.embedding_model),
  }
}

function toForm(stored: OrgModelConfigResponse['stored']): OrgModelForm {
  const text = (key: keyof OrgModelForm): string => String(stored?.[key] ?? '')
  return {
    llm_provider: text('llm_provider'),
    llm_model: text('llm_model'),
    embedding_model: text('embedding_model'),
  }
}

export function useOrgModelConfig() {
  const form = ref<OrgModelForm>({ llm_provider: '', llm_model: '', embedding_model: '' })
  const effective = ref<Record<string, unknown>>({})
  const busy = ref(false)
  const error = ref('')
  const saved = ref(false)
  const hasStored = ref(false)

  function apply(res: OrgModelConfigResponse): void {
    form.value = toForm(res.stored)
    effective.value = res.effective ?? {}
    hasStored.value = !!res.stored
  }

  async function run(action: () => Promise<OrgModelConfigResponse>, label: string): Promise<boolean> {
    busy.value = true
    error.value = ''
    try {
      apply(await action())
      return true
    } catch (err) {
      logger.error(`Org model config ${label} failed:`, err)
      error.value = extractApiErrorMessage(err, '')
      return false
    } finally {
      busy.value = false
    }
  }

  const load = (): Promise<boolean> => {
    saved.value = false
    return run(() => apiClient.call('get', '/api/knowledge_base/org-config'), 'load')
  }

  const save = async (): Promise<boolean> => {
    const ok = await run(
      () => apiClient.call('put', '/api/knowledge_base/org-config', { body: toPayload(form.value) }),
      'save',
    )
    saved.value = ok
    return ok
  }

  const effectiveText = (key: keyof OrgModelForm): string => String(effective.value[key] ?? '')

  return { form, effective, busy, error, saved, hasStored, load, save, effectiveText }
}
