// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The approver is told what of the steps' order is missing, in the plan and on a step's own approval (#24553).

import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import PlanApprovalSteps from '../PlanApprovalSteps.vue'
import StepApprovalCard from '../StepApprovalCard.vue'
import type { OrderWarning } from '@/types/workflowTemplates'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const text = en.workflow.builder

const step = (step_id: string) => ({
  step_id,
  description: `Run ${step_id}`,
  command: 'ls',
  risk_level: 'low',
  risk_tier: 'low',
  status: 'pending',
})
const STEPS = [step('step_1'), step('step_2')] as never[]
const missing = (step_id: string): OrderWarning =>
  ({ code: 'prerequisite_not_offered', step_id, prerequisite: 'Back up' })
const needsBackUp = text.planPrerequisiteNotOffered.replace('{prerequisite}', 'Back up')

const left = (count: number) => text.planDetailsMore.replace('{count}', String(count))
const unmatched = (task: string, reference: string) =>
  text.planDetailReference.replace('{task}', task).replace('{reference}', reference)

const plan = (warnings?: OrderWarning[]) =>
  mount(PlanApprovalSteps, { props: { steps: STEPS, warnings }, global: { plugins: [i18n] } })
const card = (order_warnings?: OrderWarning[]) =>
  mount(StepApprovalCard, {
    props: {
      step: { ...step('step_1'), status: 'waiting_approval', order_warnings } as never,
      workflowId: 'wf-1',
      approve: async () => true,
      skip: async () => true,
    },
    global: { plugins: [i18n] },
  })

describe('plan order warnings (#24553)', () => {
  it('marks a missing prerequisite on its step and names it as that step’s description', () => {
    const w = plan([missing('step_2')])
    const [first, second] = w.findAll('[role="group"]')

    expect(first.text()).not.toContain(needsBackUp)
    expect(first.attributes('aria-describedby')).toBeUndefined()
    const described = w.find(`[id="${second.attributes('aria-describedby')}"]`)
    expect(described.text()).toContain(needsBackUp)
    expect(second.element.contains(described.element)).toBe(true)
  })

  it('says above the steps that dependencies were not understood, with the details', () => {
    const details = [{ code: 'unreadable_reference', step: 2, reference: 'x' }]
    const w = plan([{ code: 'dependencies_not_understood', details }])
    const above = w.get('[data-testid="plan-order-warnings"]')

    expect(above.text()).toContain(text.planDependenciesNotUnderstood)
    expect(above.find('li').text()).toBe(unmatched('Step 2', 'x'))
  })

  it('names a task that is no step by name, and never shows a bare task number', () => {
    const details = [
      { code: 'unreadable_reference', name: 'fetch', reference: '' },
      { code: 'cycle', steps: [1], names: ['sum'], more: 3 },
    ]
    const items = plan([{ code: 'dependencies_not_understood', details }]).findAll('li').map((li) => li.text())
    const task = (name: string) => text.planDetailTask.replace('{name}', name)

    expect(items).toEqual([
      text.planDetailNoReference.replace('{task}', task('fetch')),
      text.planDetailCycle.replace('{tasks}', ['Step 1', task('sum'), left(3)].join(', ')),
    ])
  })

  it('counts what the backend left out and what it cannot word, without showing the raw text', () => {
    const details = ['task 7: raw', { code: 'brand_new', task: 7 }]
    const w = plan([{ code: 'dependencies_not_understood', details, more: 4 }])

    expect(w.findAll('li').map((li) => li.text())).toEqual([left(6)])
    expect(w.text()).not.toContain('raw')
    expect(w.text()).not.toContain('brand_new')
  })

  it('gives unknown codes one general sentence and never shows the code', () => {
    const w = plan([{ code: 'brand_new' }, { code: 'constructor' }])

    expect(w.text().split(text.planOrderWarningUnknown)).toHaveLength(2)
    expect(w.text()).not.toContain('brand_new')
  })

  it('renders what the model wrote as text, not as markup', () => {
    const markup = '<img src=x onerror=alert(1)>'
    const unread = { code: 'unreadable_reference', name: markup, reference: markup }
    const w = plan([
      { code: 'prerequisite_not_offered', step_id: 'step_1', prerequisite: markup },
      { code: 'dependencies_not_understood', details: [unread] },
    ])

    expect(w.find('img').exists()).toBe(false)
    expect(w.find('li').text()).toBe(unmatched(text.planDetailTask.replace('{name}', markup), markup))
  })

  it.each([[undefined], [[]]])('shows nothing when there are no warnings (%s)', (warnings) => {
    const w = plan(warnings)

    expect(w.find('[role="status"]').exists()).toBe(false)
    expect(w.find('[data-testid="plan-order-warnings"]').exists()).toBe(false)
  })
})

describe('a step’s own approval (#24553)', () => {
  it('carries the step’s warning and describes the approval with it', () => {
    const w = card([missing('step_1')])
    const region = w.get('[role="region"]')

    expect(w.find(`[id="${region.attributes('aria-describedby')}"]`).text()).toContain(needsBackUp)
  })

  it('adds nothing to a step with no warnings', () => {
    const w = card([])

    expect(w.get('[role="region"]').attributes('aria-describedby')).toBeUndefined()
    expect(w.text()).not.toContain(needsBackUp)
  })
})
