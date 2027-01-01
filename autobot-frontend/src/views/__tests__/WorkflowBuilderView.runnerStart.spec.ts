// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// A canvas save selects the saved workflow, and Start leads to step 1 waiting (#21043).

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { ref, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import StepApprovalCard from '@/components/workflow/StepApprovalCard.vue'
import WorkflowCanvas from '@/components/workflow/WorkflowCanvas.vue'

type Wf = { workflow_id: string; started_at?: string; steps: Array<Record<string, unknown>> }
const route = reactive({ params: { section: 'canvas' }, meta: {}, matched: [], query: {} })
const currentWorkflow = ref<Wf | null>(null)
const SAVED: Wf = { workflow_id: 'wf-new', steps: [{ step_id: 's1', description: 'Restart nginx', command: 'x', status: 'pending', risk_tier: 'high' }] }
const STARTED: Wf = { ...SAVED, started_at: 'now', steps: [{ ...SAVED.steps[0], status: 'waiting_approval' }] }
const getWorkflowStatus = vi.fn()
const startWorkflow = vi.fn()
const createWorkflowFromTemplate = vi.fn()
const showToast = vi.fn()
const executingWorkflow = ref(false)
const loading = ref(false)
const loadError = ref<string | null>(null)

vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({
    push: (p: string) => { route.params.section = p.split('/').pop()! },
    replace: async (to: { query?: Record<string, string> }) => { if (to?.query) route.query = to.query },
  }),
}))

vi.mock('@/composables/useWorkflowBuilder', async () => {
  const { ref: r, computed: c } = await import('vue')
  return {
    useWorkflowBuilder: () => new Proxy({
      loading, executingWorkflow, loadingCapabilities: r(false), error: loadError,
      activeWorkflows: r([]), completedWorkflows: r([]), currentWorkflow,
      stepsAwaitingApproval: c(() => currentWorkflow.value?.steps.filter((s) => s.status === 'waiting_approval') ?? []),
      pendingApproval: r(null), orchestrationStatus: r(null), executionStrategies: r([]), agentCapabilities: r([]),
      agentPerformance: r([]), exampleWorkflows: r([]), workflowNodes: r([]), selectedNodeId: r(null), templates: r([]),
      hasActiveWorkflows: c(() => false), exportCanvasToSteps: () => SAVED.steps,
      approveStep: async () => true, skipStep: async () => true,
      getWorkflowStatus, startWorkflow, createWorkflowFromTemplate,
    } as Record<string, unknown>, {
      get: (t, key: string) => (key in t ? t[key] : vi.fn().mockResolvedValue(undefined)),
    }),
  }
})
vi.mock('@/composables/useWorkflowTemplates', () => ({ useWorkflowTemplates: () => ({ fetchTemplateDetail: vi.fn() }) }))
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast }) }))

import WorkflowBuilderView from '../WorkflowBuilderView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const stubs = Object.fromEntries(['WorkflowTemplateGallery', 'WorkflowNotificationConfig', 'WorkflowHistory',
  'OrchestrationVisualizer', 'WorkflowLiveDashboard', 'GUIAutomationControls', 'ScreenCaptureViewer', 'VideoProcessor',
  'MediaGallery', 'PlanBeforeBuildingAction', 'RouterLink', 'WorkflowCanvas'].map((k) => [k, true]))

describe('WorkflowBuilderView runner start (#21043)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    route.params.section = 'canvas'
    currentWorkflow.value = null
    executingWorkflow.value = false
    loading.value = false
    route.query = {}
    loadError.value = null
    createWorkflowFromTemplate.mockResolvedValue('wf-new')
    getWorkflowStatus.mockImplementation(async () => { currentWorkflow.value = SAVED; return SAVED })
    startWorkflow.mockImplementation(async () => { currentWorkflow.value = STARTED; return 'confirmed' })
  })

  it('selects the saved workflow after a canvas save', async () => {
    const w = mount(WorkflowBuilderView, { global: { plugins: [i18n], stubs, mocks: { $route: route } } })
    w.findComponent(WorkflowCanvas).vm.$emit('save-workflow', 'My flow', '')
    await flushPromises()
    expect(getWorkflowStatus).toHaveBeenCalledWith('wf-new')
    expect(route.params.section).toBe('runner')
    expect(currentWorkflow.value).toEqual(SAVED)
  })

  it('Start runs the workflow and step 1 shows its approval card', async () => {
    const w = mount(WorkflowBuilderView, { global: { plugins: [i18n], stubs, mocks: { $route: route } } })
    w.findComponent(WorkflowCanvas).vm.$emit('save-workflow', 'My flow', '')
    await flushPromises()
    expect(w.findAllComponents(StepApprovalCard)).toHaveLength(0)
    await w.findAll('button').find((b) => b.text() === 'Start')!.trigger('click')
    await flushPromises()
    expect(startWorkflow).toHaveBeenCalledWith('wf-new')
    expect(w.findAllComponents(StepApprovalCard)).toHaveLength(1)
    expect(w.text()).toContain('Restart nginx')
  })

  it('a list click selects through getWorkflowStatus', async () => {
    route.params.section = 'runner'
    const w = mount(WorkflowBuilderView, { global: { plugins: [i18n], stubs, mocks: { $route: route } } })
    w.findComponent({ name: 'WorkflowRunner' }).vm.$emit('select-workflow', 'wf-9')
    await flushPromises()
    expect(getWorkflowStatus).toHaveBeenCalledWith('wf-9')
  })

  const runner = () => mount(WorkflowBuilderView, { global: { plugins: [i18n], stubs, mocks: { $route: route } } })
  const toasts = (type: string) => showToast.mock.calls.filter((c) => c[1] === type).map((c) => c[0])

  it('a failed start shows the start-failed error and no success toast', async () => {
    route.params.section = 'runner'
    startWorkflow.mockResolvedValue('failed')
    const w = runner()
    w.findComponent({ name: 'WorkflowRunner' }).vm.$emit('start-workflow', 'wf-1')
    await flushPromises()
    expect(toasts('error')).toEqual([en.workflow.builder.startFailed])
    expect(toasts('success')).toEqual([])
  })

  it('a failed select (status fetch returns null) shows the select-failed error', async () => {
    route.params.section = 'runner'
    getWorkflowStatus.mockResolvedValue(null)
    const w = runner()
    w.findComponent({ name: 'WorkflowRunner' }).vm.$emit('select-workflow', 'wf-404')
    await flushPromises()
    expect(toasts('error')).toEqual([en.workflow.builder.selectFailed])
  })

  it('a canvas save whose fetch fails reports the error and no success toast', async () => {
    getWorkflowStatus.mockResolvedValue(null)
    const w = runner()
    w.findComponent(WorkflowCanvas).vm.$emit('save-workflow', 'My flow', '')
    await flushPromises()
    expect(toasts('error')).toEqual([en.workflow.builder.selectFailed])
    expect(toasts('success')).toEqual([])
  })

  it('a canvas save whose fetch succeeds shows the saved toast', async () => {
    const w = runner()
    w.findComponent(WorkflowCanvas).vm.$emit('save-workflow', 'My flow', '')
    await flushPromises()
    expect(toasts('success')).toEqual(['Workflow "My flow" saved'])
    expect(toasts('error')).toEqual([])
  })

  it('a second Start while one is in flight does not start twice', async () => {
    route.params.section = 'runner'
    startWorkflow.mockImplementation(async () => {
      executingWorkflow.value = true
      await new Promise((r) => setTimeout(r, 0))
      executingWorkflow.value = false
      return 'confirmed'
    })
    const w = runner()
    const r = w.findComponent({ name: 'WorkflowRunner' })
    r.vm.$emit('start-workflow', 'wf-1')
    r.vm.$emit('start-workflow', 'wf-1')
    await flushPromises()
    expect(startWorkflow).toHaveBeenCalledTimes(1)
  })

  // #21142: Re-run starts through the same handler as Start: one toast, and an accepted start is remembered.
  it.each([
    ['confirmed', 'success'],
    ['unconfirmed', 'warning'],
    ['failed', 'error'],
  ] as const)('a re-run whose start is %s shows one %s toast', async (outcome, type) => {
    route.params.section = 'history'
    startWorkflow.mockResolvedValue(outcome)
    getWorkflowStatus.mockResolvedValue({ ...SAVED, workflow_id: 'wf-old', name: 'Old flow' })
    const w = runner()
    w.findComponent({ name: 'WorkflowHistory' }).vm.$emit('re-run', 'wf-old')
    await flushPromises()
    expect(startWorkflow).toHaveBeenCalledTimes(1)
    expect(showToast.mock.calls.map((c) => c[1])).toEqual([type])
    if (outcome === 'confirmed') expect(toasts('success')[0]).toContain('Old flow')
    const accepted = w.findComponent({ name: 'WorkflowRunner' }).props('acceptedStarts') as Set<string>
    expect(accepted.has('wf-new')).toBe(outcome !== 'failed')
  })

  it('says a re-run was created but not started while another start is in flight', async () => {
    route.params.section = 'history'
    executingWorkflow.value = true
    getWorkflowStatus.mockResolvedValue({ ...SAVED, workflow_id: 'wf-old', name: 'Old flow' })
    const w = runner()
    w.findComponent({ name: 'WorkflowHistory' }).vm.$emit('re-run', 'wf-old')
    await flushPromises()
    expect(startWorkflow).not.toHaveBeenCalled()
    expect(toasts('warning')).toEqual([en.workflow.builder.rerunNotStarted.replace('{name}', 'Old flow')])
  })

  // #14007: a chat workflow anchor arrives as `?workflow=<id>`.
  it('opens a linked workflow that is not in the active list, once, and then a second link', async () => {
    route.params.section = 'overview'
    route.query = { workflow: 'wf-done' }
    getWorkflowStatus.mockImplementation(async (id: string) => {
      currentWorkflow.value = { ...SAVED, workflow_id: id }
      return currentWorkflow.value
    })
    runner()
    await flushPromises()
    expect(route.params.section).toBe('runner')
    expect(currentWorkflow.value?.workflow_id).toBe('wf-done')
    expect(route.query).toEqual({})
    expect(getWorkflowStatus).toHaveBeenCalledTimes(1)

    route.query = { workflow: 'wf-other' }
    await flushPromises()
    expect(currentWorkflow.value?.workflow_id).toBe('wf-other')
  })

  it('says a linked workflow could not be opened when it is gone or not the viewer\'s', async () => {
    route.params.section = 'overview'
    route.query = { workflow: 'wf-404' }
    getWorkflowStatus.mockResolvedValue(null)
    runner()
    await flushPromises()
    expect(toasts('error')).toEqual([en.workflow.builder.selectFailed])
  })

  // #21142: outside the runner tab the cards sit above the loading / error / content switch.
  it.each([
    ['waiting', false, null, '.content-body'],
    ['loading', true, null, '.loading-container'],
    ['error', false, 'services down', '.error-container'],
  ] as const)('shows the approval card in the %s state', async (_state, isLoading, failure, region) => {
    route.params.section = 'overview'
    currentWorkflow.value = STARTED
    loading.value = isLoading
    loadError.value = failure
    const w = runner()
    await flushPromises()
    expect(w.find(region).exists()).toBe(true)
    expect(w.get('[data-testid="step-approval-list"]').findAllComponents(StepApprovalCard)).toHaveLength(1)
  })
})
