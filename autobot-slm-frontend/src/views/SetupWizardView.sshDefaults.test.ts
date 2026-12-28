// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// #23436: the setup wizard and the add-node dialog filled in a login user and a port of their own, so a fleet
// configured with others was still tested and registered with those. They leave both out now, and the backend's
// configured defaults apply; what a person types is still sent.

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import type { Component } from 'vue'
import en from '@/locales/en.json'

const api = vi.hoisted(() => ({
  getNodes: vi.fn(),
  getRoles: vi.fn().mockResolvedValue([]),
  registerNode: vi.fn().mockResolvedValue({}),
  testConnection: vi.fn().mockResolvedValue({ success: true }),
  enrollNode: vi.fn(),
  updateNode: vi.fn(),
  updateNodeRoles: vi.fn(),
  replaceNode: vi.fn(),
  upsertSecret: vi.fn(),
  listSecrets: vi.fn().mockResolvedValue([]),
  getSecretValue: vi.fn(),
  getWizardStatus: vi.fn().mockResolvedValue({ current_step: 'add_nodes', completed_steps: [] }),
  completeWizardStep: vi.fn().mockResolvedValue(undefined),
  skipWizardSetup: vi.fn(),
  provisionWizardFleet: vi.fn(),
  validateWizardFleet: vi.fn().mockResolvedValue({}),
}))

vi.mock('@/composables/useSlmApi', () => ({ useSlmApi: () => api }))
vi.mock('@/stores/provision', () => ({
  useProvisionStore: () => ({
    status: 'idle',
    error: null,
    logs: [],
    stage: null,
    startedAt: null,
    elapsedSeconds: 0,
    currentTask: '',
    currentPhase: '',
    completedPhases: new Set<string>(),
    isRunning: false,
    isComplete: false,
    isFailed: false,
    pollingPaused: false,
    restoreFromBackend: vi.fn().mockResolvedValue(undefined),
    disconnectWs: vi.fn(),
  }),
}))
vi.mock('@/composables/useToast', () => ({
  useToast: () => ({ showToast: vi.fn(), success: vi.fn(), error: vi.fn(), info: vi.fn() }),
}))
vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {}, params: {} }),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))

import AddNodeModal from '@/components/AddNodeModal.vue'
import SetupWizardView from './SetupWizardView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const plainNode = { node_id: 'n1', hostname: 'node-1', ip_address: '192.0.2.1', status: 'pending', roles: [] }
const ownNode = { ...plainNode, node_id: 'n2', ssh_user: 'deploy', ssh_port: 2222 }

type Vm = Record<string, unknown> & Record<'addNode' | 'testAllConnections' | 'testConnection' | 'handleSubmit', () => Promise<void>>

async function open(component: Component, props: Record<string, unknown> = {}) {
  const wrapper = mount(component, { props, global: { plugins: [i18n], stubs: { Teleport: true } } })
  await flushPromises()
  return wrapper.vm as unknown as Vm
}

/** The user and port of the only call to *fn*. */
function sent(fn: ReturnType<typeof vi.fn>) {
  expect(fn).toHaveBeenCalledTimes(1)
  const { ssh_user, ssh_port } = fn.mock.calls[0][0]
  return { ssh_user, ssh_port }
}

const LEFT_OUT = { ssh_user: undefined, ssh_port: undefined }

beforeEach(() => {
  setActivePinia(createPinia())
  api.getNodes.mockResolvedValue([])
  api.registerNode.mockClear()
  api.testConnection.mockClear()
})

describe('SetupWizardView leaves the SSH defaults to the backend (#23436)', () => {
  it.each([
    [plainNode, LEFT_OUT],
    [ownNode, { ssh_user: 'deploy', ssh_port: 2222 }],
  ])('tests a node with only what it has', async (node, expected) => {
    api.getNodes.mockResolvedValue([node])
    const view = await open(SetupWizardView)
    api.testConnection.mockClear()

    await view.testAllConnections()

    expect(sent(api.testConnection)).toEqual(expected)
  })

  it.each([
    [true, 'success'],
    [false, 'failed'],
  ])('shows an answer with success %j as %s', async (success, shown) => {
    api.getNodes.mockResolvedValue([plainNode])
    const view = await open(SetupWizardView)
    api.testConnection.mockResolvedValueOnce({ success })
    expect(view.allConnectionsTested).toBe(false)

    await view.testAllConnections()

    expect((view.connectionResults as Record<string, string>).n1).toBe(shown)
    expect(view.allConnectionsTested).toBe(true)
  })

  it.each([
    ['', undefined],
    [' ', undefined],
    ['deploy', 'deploy'],
  ])('registers a node with the user %j', async (typed, expected) => {
    const view = await open(SetupWizardView)
    Object.assign(view.newNode as object, { hostname: 'node-1', ip_address: '192.0.2.1', ssh_user: typed })

    await view.addNode()

    expect(sent(api.registerNode).ssh_user).toBe(expected)
    expect((view.newNode as { ssh_user: string }).ssh_user).toBe('')
  })
})

describe('AddNodeModal leaves the SSH defaults to the backend (#23436)', () => {
  const filled = { hostname: 'node-1', ip_address: '192.0.2.1', ssh_password: 'typed', roles: ['backend'] }  // pragma: allowlist secret

  it.each([
    [{}, LEFT_OUT],
    [{ ssh_user: ' ', ssh_port: '' }, LEFT_OUT],
    [{ ssh_user: 'deploy', ssh_port: 2222 }, { ssh_user: 'deploy', ssh_port: 2222 }],
  ])('tests and registers with %j', async (typed, expected) => {
    const modal = await open(AddNodeModal, { visible: true })
    Object.assign(modal.formData as object, filled, typed)

    await modal.testConnection()
    await modal.handleSubmit()

    expect(sent(api.testConnection)).toEqual(expected)
    expect(sent(api.registerNode)).toEqual(expected)
  })
})
