// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The result panel shows what POST /pipeline/run answers, and a run with errors is not shown as
 * complete (#17274).
 */
import { describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { ref } from 'vue'
import en from '@/i18n/locales/en.json'
import type { PipelineRunResponse } from '@/composables/useKnowledgeGraph'
import PipelineRunner from '../PipelineRunner.vue'

const { runPipeline } = vi.hoisted(() => ({ runPipeline: vi.fn() }))
vi.mock('@/composables/useKnowledgeGraph', () => ({
  useKnowledgeGraph: () => ({ runPipeline, loading: ref(false), error: ref(null), clearError: vi.fn() }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const { runner, config } = en.knowledge.pipeline

const response: PipelineRunResponse = {
  document_id: 'doc-1',
  chunks_count: 11,
  entities_count: 22,
  relationships_count: 33,
  events_count: 44,
  summaries_count: 55,
  stages_completed: ['extract', 'cognify', 'load'],
  errors: [],
}

async function runWith(answer: PipelineRunResponse | null) {
  runPipeline.mockResolvedValue(answer)
  const wrapper = mount(PipelineRunner, { global: { plugins: [i18n] } })
  await wrapper.find('#document-id').setValue('doc-1')
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  return wrapper
}

describe('PipelineRunner result panel (#17274)', () => {
  it('shows the counts, the completed stages and the success heading', async () => {
    const panel = (await runWith(response)).find('.result-panel')

    expect(panel.findAll('.stat-value').map((v) => v.text())).toEqual(['11', '22', '33', '44', '55'])
    expect(panel.text()).toContain(`${config.stageExtract}, ${config.stageCognify}, ${config.stageLoad}`)
    expect(panel.text()).toContain('doc-1')
    expect(panel.find('h5').text()).toBe(runner.pipelineComplete)
    expect(panel.find('[role="alert"]').exists()).toBe(false)
  })

  it('a run with errors says so and lists them, with no success heading', async () => {
    const errors = ['first failure', 'second failure']
    const panel = (await runWith({ ...response, stages_completed: ['extract'], errors })).find('.result-panel')

    expect(panel.find('[role="alert"]').text()).toContain(runner.finishedWithErrors)
    expect(panel.findAll('li').map((li) => li.text())).toEqual(errors)
    expect(panel.text()).not.toContain(runner.pipelineComplete)
  })

  it('shows no panel when the request returned nothing', async () => {
    const wrapper = await runWith(null)

    expect(runPipeline).toHaveBeenCalledTimes(1)
    expect(wrapper.find('.result-panel').exists()).toBe(false)
  })
})
