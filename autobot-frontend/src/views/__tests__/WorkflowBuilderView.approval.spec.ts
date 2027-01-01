// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The workflow plan approval inside WorkflowBuilderView renders in the shared
// ApprovalEnvelope (#13421) and keeps its approve / reject wiring and per-step risk.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref, computed } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import ApprovalEnvelope from '@/components/approvals/ApprovalEnvelope.vue'
import StepApprovalCard from '@/components/workflow/StepApprovalCard.vue'

// `mockReset` empties a `mockResolvedValue`; an implementation given to `vi.fn` stays.
const approvePlan = vi.fn<(...args: unknown[]) => Promise<boolean>>(() => Promise.resolve(true))
const rejectPlan = vi.fn<(...args: unknown[]) => Promise<boolean>>(() => Promise.resolve(true))
const pendingApproval = ref<unknown>(null)
const loading = ref(false)
const loadError = ref<string | null>(null)
const controlWorkflow = vi.fn<(...args: unknown[]) => Promise<{ success: boolean }>>(() => Promise.resolve({ success: true }))
const routeParams = { section: 'natural-language' }
const currentWorkflow = ref<{ workflow_id: string; steps: Array<Record<string, unknown>> } | null>(null)
const stepsAwaitingApproval = computed(
  () => currentWorkflow.value?.steps.filter((s) => s.status === 'waiting_approval') ?? [],
)
// The real composable's approveStep: control call, then a status refresh the test controls.
const answer = (action: string) => async (wf: string, step: string) => (await controlWorkflow(wf, action, step)).success
const approveStep = vi.fn(answer('approve_step'))
const skipStep = vi.fn(answer('skip_step'))
const toast = vi.fn()

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: routeParams, meta: {}, matched: [], query: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))

vi.mock('@/composables/useWorkflowBuilder', async () => {
  const { ref: r, computed } = await import('vue')
  return {
    useWorkflowBuilder: () => new Proxy({
      loading,
      executingWorkflow: r(false),
      loadingCapabilities: r(false),
      error: loadError,
      activeWorkflows: r([]),
      completedWorkflows: r([]),
      currentWorkflow,
      stepsAwaitingApproval,
      approveStep,
      skipStep,
      pendingApproval,
      orchestrationStatus: r(null),
      executionStrategies: r([]),
      agentCapabilities: r([]),
      agentPerformance: r([]),
      exampleWorkflows: r([]),
      workflowNodes: r([]),
      selectedNodeId: r(null),
      templates: r([]),
      hasActiveWorkflows: computed(() => false),
      approvePlan,
      rejectPlan,
    } as Record<string, unknown>, {
      // Every loader / action this test does not care about is an inert async no-op.
      get: (target, key: string) => (key in target ? target[key] : vi.fn().mockResolvedValue(undefined)),
    }),
  }
})

vi.mock('@/composables/useWorkflowTemplates', () => ({
  useWorkflowTemplates: () => ({ fetchTemplateDetail: vi.fn() }),
}))

vi.mock('@/composables/useNotificationBus', () => ({
  useNotificationBus: () => ({ showToast: toast }),
}))

import WorkflowBuilderView from '../WorkflowBuilderView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })

const PLAN = {
  workflow_id: 'wf-1',
  plan_summary: 'Rotate the logs',
  total_steps: 2,
  estimated_total_duration: 120,
  steps: [
    { step_id: 's1', description: 'List logs', command: 'ls /var/log', risk_tier: 'low' },
    { step_id: 's2', description: 'Delete logs', command: 'rm -rf /var/log/old', risk_tier: 'critical' },
  ],
}

function mountView(realRunner = false) {
  return mount(WorkflowBuilderView, {
    global: {
      plugins: [i18n],
      mocks: { $route: { name: 'workflow-builder', params: { section: 'natural-language' }, meta: {} } },
      stubs: {
        WorkflowCanvas: true,
        WorkflowTemplateGallery: true,
        WorkflowRunner: !realRunner,
        WorkflowNotificationConfig: true,
        WorkflowHistory: true,
        OrchestrationVisualizer: true,
        WorkflowLiveDashboard: true,
        GUIAutomationControls: true,
        ScreenCaptureViewer: true,
        VideoProcessor: true,
        MediaGallery: true,
        PlanBeforeBuildingAction: true,
        RouterLink: true,
      },
    },
  })
}

describe('WorkflowBuilderView plan approval', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    pendingApproval.value = PLAN
  })

  it('renders the pending plan in the shared envelope with per-step risk', () => {
    const wrapper = mountView()
    const text = wrapper.text()
    expect(text).toContain('Rotate the logs')
    expect(text).toContain('ls /var/log')
    expect(text).toContain('Critical')
    expect(text).toContain('Low')
  })

  it('approves and rejects the plan by workflow id', async () => {
    const wrapper = mountView()
    const buttons = wrapper.findAll('button').filter((b) => /Approve & Run|Approve and Run|Reject/i.test(b.text()))
    expect(buttons.length).toBeGreaterThanOrEqual(2)
    await buttons[0].trigger('click')
    expect(approvePlan).toHaveBeenCalledWith('wf-1')
    await buttons[1].trigger('click')
    expect(rejectPlan).toHaveBeenCalledWith('wf-1', 'User rejected')
  })

  it('binds deciding from the first click until the request settles and sends no second decision', async () => {
    let settle!: (ok: boolean) => void
    approvePlan.mockImplementationOnce(() => new Promise<boolean>((r) => { settle = r }))
    const wrapper = mountView()
    const find = () => wrapper.findAll('button').filter((b) => /Approve & Run|Approve and Run|Reject/i.test(b.text()))
    await find()[0].trigger('click')
    expect(wrapper.findComponent(ApprovalEnvelope).props('deciding')).toBe(true)
    await find()[0].trigger('click')
    await find()[1].trigger('click')
    expect(approvePlan).toHaveBeenCalledTimes(1)
    expect(rejectPlan).not.toHaveBeenCalled()
    settle(false)
    await flushPromises()
    expect(wrapper.findComponent(ApprovalEnvelope).props('deciding')).toBe(false)
  })

  it('renders no approval when nothing is pending', () => {
    pendingApproval.value = null
    const wrapper = mountView()
    expect(wrapper.text()).not.toContain('Rotate the logs')
  })
})

const WAITING = {
  step_id: 's1',
  description: 'Restart nginx',
  command: 'systemctl restart nginx',
  status: 'waiting_approval',
  requires_confirmation: true,
  risk_level: 'high',
  risk_tier: 'high',
}

describe('WorkflowBuilderView step approval card (#17677)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    pendingApproval.value = null
    routeParams.section = 'canvas'
    controlWorkflow.mockReset().mockResolvedValue({ success: true })
    currentWorkflow.value = { workflow_id: 'wf-1', steps: [{ ...WAITING }] }
    loading.value = false
    loadError.value = null
  })

  const card = (w: ReturnType<typeof mountView>) => w.findAllComponents(StepApprovalCard)

  it('shows one card on the canvas tab and persists across a refresh that still says waiting', async () => {
    const wrapper = mountView()
    expect(card(wrapper)).toHaveLength(1)
    expect(wrapper.text()).toContain('Restart nginx')
    currentWorkflow.value = { workflow_id: 'wf-1', steps: [{ ...WAITING }] } // a refresh, same status
    await wrapper.vm.$nextTick()
    expect(card(wrapper)).toHaveLength(1)
  })

  it.each([
    ['waiting', '', () => {}],
    ['loading', '.loading-container', () => { loading.value = true }],
    ['error', '.error-container', () => { loadError.value = 'The lists did not load' }],
  ] as const)('keeps the cards in their scroll region while the view is %s (#21142)', (_state, shown, enter) => {
    enter()
    const wrapper = mountView()
    if (shown) expect(wrapper.find(shown).exists()).toBe(true)
    expect(wrapper.get('[data-testid="step-approval-list"]').findAllComponents(StepApprovalCard)).toHaveLength(1)
    expect(wrapper.text()).toContain('Restart nginx')
  })

  it('approves once through controlWorkflow and ignores a second click while deciding', async () => {
    let release!: () => void
    controlWorkflow.mockImplementationOnce(() => new Promise((r) => { release = () => r({ success: true }) }))
    const wrapper = mountView()
    const approve = () => wrapper.findComponent(StepApprovalCard).findAll('button').find((b) => b.text() === 'Approve')!
    await approve().trigger('click')
    await approve().trigger('click')
    expect(controlWorkflow).toHaveBeenCalledTimes(1)
    expect(controlWorkflow).toHaveBeenCalledWith('wf-1', 'approve_step', 's1')
    release()
  })

  it('removes the card when the step status leaves waiting_approval', async () => {
    const wrapper = mountView()
    currentWorkflow.value = { workflow_id: 'wf-1', steps: [{ ...WAITING, status: 'executing' }] }
    await wrapper.vm.$nextTick()
    expect(card(wrapper)).toHaveLength(0)
  })

  const click = (w: ReturnType<typeof mountView>, label: string) =>
    w.findComponent(StepApprovalCard).findAll('button').find((b) => b.text() === label)!.trigger('click')

  it('skips once through controlWorkflow with skip_step', async () => {
    const wrapper = mountView()
    await click(wrapper, 'Skip step')
    expect(controlWorkflow).toHaveBeenCalledTimes(1)
    expect(controlWorkflow).toHaveBeenCalledWith('wf-1', 'skip_step', 's1')
  })

  it('a refused answer toasts an error and keeps the card, buttons usable for a retry', async () => {
    controlWorkflow.mockResolvedValueOnce({ success: false })
    const wrapper = mountView()
    await click(wrapper, 'Approve')
    await flushPromises()
    expect(toast).toHaveBeenCalledWith('Could not confirm the step was approved; check the workflow status before trying again', 'error')
    expect(card(wrapper)).toHaveLength(1)
    await click(wrapper, 'Approve')
    expect(controlWorkflow).toHaveBeenCalledTimes(2)
  })

  it('a rejected request toasts an error, is not unhandled, and keeps the card', async () => {
    controlWorkflow.mockRejectedValueOnce(new Error('network'))
    const wrapper = mountView()
    await click(wrapper, 'Skip step')
    await flushPromises()
    expect(toast).toHaveBeenCalledWith('Could not confirm the step was skipped; check the workflow status before trying again', 'error')
    expect(card(wrapper)).toHaveLength(1)
    const buttons = wrapper.findComponent(StepApprovalCard).findAll('button')
    expect(buttons.every((b) => b.attributes('disabled') === undefined)).toBe(true)
  })

  it('shows exactly one card on the runner tab (the runner draws it, the view does not)', () => {
    routeParams.section = 'runner'
    expect(card(mountView(true))).toHaveLength(1)
  })
})
