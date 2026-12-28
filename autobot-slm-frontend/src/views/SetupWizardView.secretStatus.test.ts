// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Issue #23103 -- the setup wizard must read only whether hf_token is set on
 * load, never its plaintext value (no `/secrets/{key}/value` call).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { ref, computed, reactive } from 'vue'
import en from '@/locales/en.json'

// Mirrors every member SetupWizardView actually reads off the store. A member
// missing here is not a soft failure: `restoreFromBackend` and `disconnectWs`
// are lifecycle calls, so an omission throws during mount and fails all of
// these tests for a reason unrelated to what they assert.
const provisionState = {
  status: ref<'idle' | 'running' | 'completed' | 'failed'>('idle'),
  error: ref<string | null>(null),
  logs: ref<string[]>([]),
  stage: ref<string | null>('provision'),
  startedAt: ref<number | null>(null),
  elapsedSeconds: ref(0),
  currentTask: ref(''),
  currentPhase: ref(''),
  completedPhases: ref<Set<string>>(new Set<string>()),
}

// `reactive` rather than a plain object: a Pinia store unwraps refs on property
// access, so the component reads `provisionStore.stage` as a string. A plain
// object hands back the Ref itself and `stage.replace` throws -- which is a
// mock-shaped failure, not a finding about the component.
vi.mock('@/stores/provision', () => ({
  useProvisionStore: () => reactive({
    status: provisionState.status,
    error: provisionState.error,
    logs: provisionState.logs,
    stage: provisionState.stage,
    startedAt: provisionState.startedAt,
    elapsedSeconds: provisionState.elapsedSeconds,
    currentTask: provisionState.currentTask,
    currentPhase: provisionState.currentPhase,
    completedPhases: provisionState.completedPhases,
    isRunning: computed(() => provisionState.status.value === 'running'),
    isComplete: computed(() => provisionState.status.value === 'completed'),
    isFailed: computed(() => provisionState.status.value === 'failed'),
    start: vi.fn(),
    restoreFromBackend: vi.fn().mockResolvedValue(undefined),
    connectWs: vi.fn(),
    disconnectWs: vi.fn(),
    reset: vi.fn(),
    pollingPaused: ref(false),
    retryPolling: vi.fn(),
  }),
}))

const provisionWizardFleet = vi.fn().mockResolvedValue(undefined)
const getSecretValue = vi.fn()
const listSecrets = vi.fn()

vi.mock('@/composables/useSlmApi', () => ({
  useSlmApi: () => ({
    getNodes: vi.fn().mockResolvedValue([]),
    getRoles: vi.fn().mockResolvedValue([]),
    registerNode: vi.fn(),
    testConnection: vi.fn(),
    enrollNode: vi.fn(),
    updateNodeRoles: vi.fn(),
    upsertSecret: vi.fn(),
    getSecretValue,
    listSecrets,
    getWizardStatus: vi.fn().mockResolvedValue({ current_step: 'configure_secrets', completed_steps: [] }),
    completeWizardStep: vi.fn().mockResolvedValue(undefined),
    skipWizardSetup: vi.fn(),
    provisionWizardFleet,
    validateWizardFleet: vi.fn().mockResolvedValue({}),
  }),
}))

vi.mock('@/composables/useToast', () => ({
  useToast: () => ({ showToast: vi.fn(), success: vi.fn(), error: vi.fn(), info: vi.fn() }),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {}, params: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))

import SetupWizardView from './SetupWizardView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

async function mountWizard() {
  const wrapper = mount(SetupWizardView, { global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper
}

describe('SetupWizardView secrets step (#23103)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    getSecretValue.mockReset()
    listSecrets.mockReset()
  })

  it('never fetches a plaintext secret value on load', async () => {
    listSecrets.mockResolvedValue([{ key: 'hf_token', category: 'api_key', description: '' }])
    await mountWizard()

    expect(listSecrets).toHaveBeenCalled()
    expect(getSecretValue).not.toHaveBeenCalled()
  })

  it('shows the already-set hint and keeps the input empty for a set token', async () => {
    listSecrets.mockResolvedValue([{ key: 'hf_token', category: 'api_key', description: '' }])
    const wrapper = await mountWizard()

    expect(wrapper.text()).toContain(en.setupWizardView.keyAlreadySetHint)
    const input = wrapper.find('input[type="password"]')
    expect((input.element as HTMLInputElement).value).toBe('')
  })

  it('shows no hint when the token is unset', async () => {
    listSecrets.mockResolvedValue([])
    const wrapper = await mountWizard()

    expect(wrapper.text()).not.toContain(en.setupWizardView.keyAlreadySetHint)
  })
})
