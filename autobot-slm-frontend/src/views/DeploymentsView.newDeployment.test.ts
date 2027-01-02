// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * #21629 — what the unmounted DeploymentWizard did and the New Deployment dialog did not:
 * register the target node from the dialog, show each node's status, fall back to the built-in
 * roles when the role list cannot be read, choose a role's dependencies, and stay shut while
 * the deployment is being created.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import en from '@/locales/en.json'
import DeploymentsView from './DeploymentsView.vue'

const h = vi.hoisted(() => ({
  nodes: [] as Record<string, unknown>[],
  roles: null as Record<string, unknown>[] | null,
  nodeReadFails: false,
  nodeReadHeld: null as Promise<void> | null,
}))

// Plain functions rather than `vi.fn`s: the suite runs with `mockReset: true`.
vi.mock('@/composables/useSlmApi', () => ({
  useSlmApi: () => ({
    getDeployments: async () => [],
    getBlueGreenDeployments: async () => ({ deployments: [] }),
    getRoleOwners: async () => ({}),
    getNodes: async () => {
      await h.nodeReadHeld
      if (h.nodeReadFails) throw new Error('node list unavailable')
      return [...h.nodes]
    },
    getRoles: async () => {
      if (!h.roles) throw new Error('role list unavailable')
      return h.roles
    },
  }),
}))

vi.mock('@/composables/useSlmWebSocket', () => ({
  useSlmWebSocket: () => ({
    connect: () => {},
    disconnect: () => {},
    subscribeAll: () => {},
    onDeploymentStatus: () => {},
    onRollbackEvent: () => {},
  }),
}))

vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {}, params: {} }),
  useRouter: () => ({ push: () => {}, replace: () => {} }),
}))

vi.mock('@/components/AddNodeModal.vue', () => ({
  default: {
    name: 'AddNodeModal',
    props: ['visible'],
    emits: ['added', 'close'],
    data: () => ({ added: { node_id: 'node-new', hostname: 'node-new', ip_address: '10.0.0.1', status: 'pending', roles: [] } }),
    template: `<button data-testid="stub-register" @click="$emit('added', added)">register</button>`,
  },
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

const node = (id: string, status: string) => ({
  node_id: id,
  hostname: id,
  ip_address: '10.0.0.1',
  status,
  roles: [],
})

const role = (name: string, dependencies: string[] = []) => ({
  name,
  description: `${name} role`,
  category: 'core',
  dependencies,
})

type Vm = {
  showWizard: boolean
  isCreatingDeployment: boolean
  newDeployment: { node_id: string; roles: string[] }
}

async function openDialog() {
  const wrapper = mount(DeploymentsView, { global: { plugins: [i18n], stubs: { Teleport: true } } })
  await flushPromises()
  const vm = wrapper.vm as unknown as Vm
  vm.showWizard = true
  await flushPromises()
  return { wrapper, vm }
}

describe('DeploymentsView new deployment dialog (#21629)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    h.nodes = []
    h.nodeReadFails = false
    h.nodeReadHeld = null
    h.roles = [role('backend', ['database']), role('database')]
  })

  it('registers a node from the dialog and selects it', async () => {
    const { wrapper, vm } = await openDialog()
    expect(wrapper.find('[data-testid="stub-register"]').exists()).toBe(false)

    await wrapper.get('[data-testid="deploy-add-node"]').trigger('click')
    h.nodes = [node('node-new', 'pending')]
    await wrapper.get('[data-testid="stub-register"]').trigger('click')
    await flushPromises()

    expect(vm.newDeployment.node_id).toBe('node-new')
    expect(wrapper.get('select').element.value).toBe('node-new')
  })

  it('keeps a registered node as the target when the node list cannot be read again', async () => {
    const { wrapper, vm } = await openDialog()
    await wrapper.get('[data-testid="deploy-add-node"]').trigger('click')
    h.nodeReadFails = true
    await wrapper.get('[data-testid="stub-register"]').trigger('click')
    await flushPromises()

    expect(vm.newDeployment.node_id).toBe('node-new')
    expect(wrapper.get('select').element.value).toBe('node-new')
  })

  it.each([
    ['another target was chosen', 'node-a'],
    ['the dialog was closed and opened again', ''],
  ])('does not select a registered node when %s during the refresh', async (change, expected) => {
    h.nodes = [node('node-a', 'online')]
    const { wrapper, vm } = await openDialog()
    await wrapper.get('[data-testid="deploy-add-node"]').trigger('click')
    let release: () => void = () => {}
    h.nodeReadHeld = new Promise<void>((resolve) => (release = resolve))
    h.nodes = [node('node-a', 'online'), node('node-new', 'pending')]
    await wrapper.get('[data-testid="stub-register"]').trigger('click')

    if (change === 'another target was chosen') await wrapper.get('select').setValue('node-a')
    else {
      vm.showWizard = false
      await flushPromises()
      vm.showWizard = true
      await flushPromises()
    }
    release()
    await flushPromises()

    expect(vm.newDeployment.node_id).toBe(expected)
  })

  it('says the role list may be out of date when it cannot be read again', async () => {
    const { wrapper, vm } = await openDialog()
    const notice = '[data-testid="roles-may-be-old"]'
    const reopen = async () => {
      vm.showWizard = false
      await flushPromises()
      vm.showWizard = true
      await flushPromises()
    }
    expect(wrapper.find(notice).exists()).toBe(false)

    h.roles = null
    await reopen()
    expect(wrapper.get(notice).text()).toContain(en.deploymentsView.roleListMayBeOld)
    expect(wrapper.text()).toContain('database role')

    h.roles = [role('database')]
    await reopen()
    expect(wrapper.find(notice).exists()).toBe(false)
  })

  it.each([
    ['a chain', []],
    ['a cycle', ['backend']],
  ])('follows %s of dependencies when choosing and when taking out', async (_name, back) => {
    h.roles = [role('backend', ['database']), role('database', ['storage']), role('storage', back), role('frontend')]
    const { wrapper, vm } = await openDialog()
    const click = (name: string) =>
      wrapper.findAll('div.cursor-pointer').find((d) => d.text().includes(`${name} role`))!.trigger('click')

    await click('frontend')
    await click('backend')
    expect(vm.newDeployment.roles).toEqual(['frontend', 'backend', 'database', 'storage'])

    await click('storage')
    expect(vm.newDeployment.roles).toEqual(['frontend'])
  })

  it('reads the nodes and roles again each time it opens', async () => {
    const { wrapper, vm } = await openDialog()
    vm.showWizard = false
    await flushPromises()
    h.nodes = [node('node-later', 'online')]
    h.roles = [role('frontend')]
    vm.showWizard = true
    await flushPromises()

    expect(wrapper.get('select').text()).toContain('node-later')
    expect(wrapper.text()).toContain('frontend role')
  })

  it('does not choose a needed role that is not listed', async () => {
    h.roles = [role('backend', ['not-listed'])]
    const { wrapper, vm } = await openDialog()
    await wrapper.findAll('div.cursor-pointer').find((d) => d.text().includes('backend role'))!.trigger('click')

    expect(vm.newDeployment.roles).toEqual(['backend'])
  })

  it('forgets a target that is gone when it opens again, unless the list could not be read', async () => {
    h.nodes = [node('node-a', 'online')]
    const { wrapper, vm } = await openDialog()
    await wrapper.get('select').setValue('node-a')
    const reopen = async () => {
      vm.showWizard = false
      await flushPromises()
      vm.showWizard = true
      await flushPromises()
    }

    h.nodes = []
    h.nodeReadFails = true
    await reopen()
    expect(vm.newDeployment.node_id).toBe('node-a')

    h.nodeReadFails = false
    await reopen()
    expect(vm.newDeployment.node_id).toBe('')
  })

  it('takes no change while the deployment is being sent', async () => {
    const { wrapper, vm } = await openDialog()
    vm.isCreatingDeployment = true
    await flushPromises()

    for (const control of ['[data-testid="deploy-add-node"]', 'select', '#force-deploy']) {
      expect(wrapper.get(control).attributes('disabled'), control).toBeDefined()
    }
    await wrapper.findAll('div.cursor-pointer').find((d) => d.text().includes('backend role'))!.trigger('click')
    expect(vm.newDeployment.roles).toEqual([])
  })

  it("shows each node's status in the target list", async () => {
    h.nodes = [node('node-a', 'offline')]
    const { wrapper } = await openDialog()

    expect(wrapper.get('select').text()).toContain('node-a (10.0.0.1) - offline')
  })

  it('offers the built-in roles when the role list cannot be read', async () => {
    h.roles = null
    const { wrapper } = await openDialog()

    expect(wrapper.text()).toContain('slm-backend')
  })

  it('chooses the roles a role depends on, and takes out only the role clicked', async () => {
    const { wrapper, vm } = await openDialog()
    const row = () => wrapper.findAll('div.cursor-pointer').find((d) => d.text().includes('backend role'))!

    await row().trigger('click')
    expect(vm.newDeployment.roles).toEqual(['backend', 'database'])

    await row().trigger('click')
    expect(vm.newDeployment.roles).toEqual(['database'])
  })

  it('has no close button while the deployment is being created, and one when idle', async () => {
    const { wrapper, vm } = await openDialog()
    expect(wrapper.find('.aui-dialog-close').exists()).toBe(true)

    vm.isCreatingDeployment = true
    await flushPromises()
    await wrapper.get('.aui-dialog-overlay').trigger('click')

    expect(wrapper.find('.aui-dialog-close').exists()).toBe(false)
    expect(vm.showWizard).toBe(true)
  })
})
