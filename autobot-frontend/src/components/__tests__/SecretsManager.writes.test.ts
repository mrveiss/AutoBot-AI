// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * SecretsManager writes and reloads: a user-secret delete takes the same path as the
 * system vault's (#20732), and overlapping loads keep the newest result (#20734).
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createPinia, setActivePinia } from 'pinia'
import { HttpError } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import SecretsManager from '../security/SecretsManager.vue'

const getSecrets = vi.fn()
const deleteSecret = vi.fn()
const createSecret = vi.fn()
const confirm = vi.fn()

vi.mock('@/utils/SecretsApiClient', () => ({
  secretsApiClient: {
    getSecrets: (...args: unknown[]) => getSecrets(...args),
    getSecretsStats: vi.fn().mockResolvedValue({ total: 0, by_type: {}, by_scope: {} }),
    createSecret: (...args: unknown[]) => createSecret(...args),
    getSecret: vi.fn(),
    updateSecret: vi.fn(),
    deleteSecret: (...args: unknown[]) => deleteSecret(...args),
    transferSecrets: vi.fn(),
  },
}))
vi.mock('@/composables/security/useSecretsInfraApi', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/composables/security/useSecretsInfraApi')>()),
  useSecretsInfraApi: () => ({
    fetchInfraHosts: vi.fn().mockResolvedValue({ hosts: [] }),
    fetchSecretsUsage: vi.fn().mockResolvedValue({}),
    deleteInfraHost: vi.fn(),
  }),
}))
vi.mock('@/composables/useConfirmDialog', () => ({
  useConfirmDialog: () => ({ confirm: (...args: unknown[]) => confirm(...args) }),
}))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => ({ isAdmin: false }) }))
vi.mock('@/composables/useSessionActivityLogger', () => ({
  useSessionActivityLogger: () => ({ logSecretUsage: vi.fn() }),
}))
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({ info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en }, missingWarn: false, fallbackWarn: false })

const secret = (id: string) => ({ id, name: id, type: 'api_key', scope: 'general', chat_id: null, tags: [] })
const listing = (...ids: string[]) => ({ secrets: ids.map(secret), system_vault: { available: true, secrets: [] } })

type ManagerVm = {
  secrets: Array<{ id: string }>
  openCreateModal: () => void
  saveSecret: () => Promise<void>
  secretForm: Record<string, unknown>
  showCreateModal: boolean
  loadSecrets: () => Promise<void>
  confirmDelete: (s: unknown) => void
  deleteSecret: () => Promise<void>
}

async function mountManager() {
  const wrapper = mount(SecretsManager, {
    global: {
      plugins: [i18n],
      stubs: {
        BaseModal: { template: '<div class="modal-stub"><slot /><slot name="footer" /></div>' },
        ShareSecretDialog: true,
        Teleport: true,
      },
    },
  })
  await flushPromises()
  return { wrapper, vm: wrapper.vm as unknown as ManagerVm }
}

async function deleteUserSecret(vm: ManagerVm) {
  vm.confirmDelete(secret('s1'))
  await vm.deleteSecret()
  await flushPromises()
}

describe('SecretsManager writes and reloads (#20732, #20734)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    getSecrets.mockReset().mockResolvedValue(listing('s1'))
    deleteSecret.mockReset()
    createSecret.mockReset()
    confirm.mockReset()
  })

  it('keeps the newer load when an older one answers last (#20734)', async () => {
    let answerFirst: (v: unknown) => void = () => {}
    getSecrets.mockReset()
      .mockImplementationOnce(() => new Promise((resolve) => { answerFirst = resolve }))
      .mockResolvedValue(listing('fresh'))
    const { vm } = await mountManager()
    await vm.loadSecrets()
    answerFirst(listing('stale'))
    await flushPromises()
    expect(vm.secrets.map((s) => s.id)).toEqual(['fresh'])
  })

  it('a delete refused for dependents lists them in a second confirm, then forces it', async () => {
    deleteSecret
      .mockRejectedValueOnce(new HttpError(409, 'Conflict', {
        detail: {
          code: 'secret_has_dependents',
          dependents: [{ dependent_kind: 'service', dependent_id: 'scheduler' }],
          dependents_digest: 'digest-1',
        },
      }))
      .mockResolvedValueOnce({})
    confirm.mockResolvedValue(true)
    const { vm } = await mountManager()
    await deleteUserSecret(vm)
    expect(confirm.mock.calls[0][0].message).toContain('service:scheduler')
    expect(deleteSecret).toHaveBeenCalledTimes(2)
    expect(deleteSecret).toHaveBeenNthCalledWith(1, 's1', { chatId: null })
    expect(deleteSecret).toHaveBeenNthCalledWith(2, 's1', { chatId: null, dependentsDigest: 'digest-1' })
  })

  it('a dependent added after the first list is shown and confirmed again before the delete is forced (#21039)', async () => {
    const refusal = (digest: string, ids: string[]) =>
      new HttpError(409, 'Conflict', {
        detail: {
          code: 'secret_has_dependents',
          dependents: ids.map((id) => ({ dependent_kind: 'service', dependent_id: id })),
          dependents_digest: digest,
        },
      })
    deleteSecret
      .mockRejectedValueOnce(refusal('d1', ['scheduler']))
      .mockRejectedValueOnce(refusal('d2', ['scheduler', 'late']))
      .mockResolvedValueOnce({})
    confirm.mockResolvedValue(true)
    const { vm } = await mountManager()
    await deleteUserSecret(vm)
    expect(confirm.mock.calls[1][0].message).toContain('service:late')
    expect(deleteSecret).toHaveBeenNthCalledWith(2, 's1', { chatId: null, dependentsDigest: 'd1' })
    expect(deleteSecret).toHaveBeenNthCalledWith(3, 's1', { chatId: null, dependentsDigest: 'd2' })
  })

  it('a failed delete shows the unconfirmed-write alert and reloads the list', async () => {
    deleteSecret.mockRejectedValue(new HttpError(500, 'Server Error'))
    const { wrapper, vm } = await mountManager()
    const loadsBefore = getSecrets.mock.calls.length
    await deleteUserSecret(vm)
    expect(wrapper.get('[data-testid="secrets-write-failed"]').text()).toBe(en.security.secretsManager.writeFailed)
    expect(getSecrets.mock.calls.length).toBe(loadsBefore + 1)
  })

  it('a failed save keeps the form and its input open, shows one alert, and reloads the list', async () => {
    createSecret.mockRejectedValue(new HttpError(500, 'Server Error'))
    const { wrapper, vm } = await mountManager()
    const loadsBefore = getSecrets.mock.calls.length
    vm.openCreateModal()
    Object.assign(vm.secretForm, { type: 'api_key', name: 'OPENAI_API_KEY', scope: 'general', value: 'sk-test' })
    await vm.saveSecret()
    await flushPromises()
    expect(vm.showCreateModal).toBe(true)
    expect(vm.secretForm.value).toBe('sk-test')
    expect(wrapper.get('[data-testid="secret-save-failed"]').text()).toBe(en.security.secretsManager.writeFailed)
    expect(wrapper.find('[data-testid="secrets-write-failed"]').exists()).toBe(false)
    expect(getSecrets.mock.calls.length).toBe(loadsBefore + 1)
  })
  it('the VNC companion uses the form as it was when Save was pressed, not after a Cancel reset (#22144)', async () => {
    let created: (v: unknown) => void = () => {}
    createSecret.mockReset()
      .mockImplementationOnce(() => new Promise((resolve) => { created = resolve }))
      .mockResolvedValue({})
    const { vm } = await mountManager()
    vm.openCreateModal()
    Object.assign(vm.secretForm, {
      type: 'infrastructure_host', name: 'box', host: 'vnc.example.test', ssh_port: 22, vnc_port: 5900,
      username: 'alice', auth_type: 'password', ssh_password: 'ssh-pw', capabilities: ['ssh', 'vnc'], vnc_password: 'vnc-pw', // pragma: allowlist secret
    })
    const saving = vm.saveSecret()
    Object.assign(vm.secretForm, { vnc_password: '', capabilities: [] }) // Cancel resets the form in place mid-request
    created({ data: { id: 'h1' } })
    await saving
    await flushPromises()
    expect(createSecret).toHaveBeenCalledTimes(2)
    expect(createSecret.mock.calls[1][0]).toMatchObject({ type: 'password', value: 'vnc-pw', metadata: { vnc_host_id: 'h1' } })
  })

  const boxForm = (ports: Record<string, unknown>) => ({
    type: 'infrastructure_host', name: 'box', host: 'vnc.example.test', username: 'alice', auth_type: 'password',
    ssh_password: 'x'.repeat(12), capabilities: ['ssh', 'vnc'], ...ports,
  })

  it('saves the raw VNC port and the web port as two fields of the host (#24495)', async () => {
    createSecret.mockResolvedValue({ data: { id: 'h1' } })
    const { vm } = await mountManager()
    vm.openCreateModal()
    Object.assign(vm.secretForm, boxForm({ vnc_port: 5911, novnc_port: 6190 }))
    await vm.saveSecret()
    await flushPromises()
    expect(createSecret.mock.calls[0][0]).toMatchObject({ metadata: { vnc_port: 5911, novnc_port: 6190 } })
  })

  it('does not save a host whose web port is no port number (#24495)', async () => {
    const { vm } = await mountManager()
    vm.openCreateModal()
    Object.assign(vm.secretForm, boxForm({ vnc_port: 5911, novnc_port: 70000 }))
    await vm.saveSecret()
    await flushPromises()
    expect(createSecret).not.toHaveBeenCalled()
  })

  it('drops a bad web port of a host that no longer offers VNC (#24495)', async () => {
    createSecret.mockResolvedValue({ data: { id: 'h1' } })
    const { vm } = await mountManager()
    vm.openCreateModal()
    Object.assign(vm.secretForm, boxForm({ capabilities: ['ssh'], vnc_port: 5911, novnc_port: 70000 }))
    await vm.saveSecret()
    await flushPromises()
    expect(createSecret.mock.calls[0][0]).toMatchObject({ metadata: { vnc_port: 5911, novnc_port: null } })
  })

  it('the database_url value field shows the whole connection-string placeholder (#23632)', async () => {
    const { wrapper, vm } = await mountManager()
    vm.openCreateModal()
    vm.secretForm.type = 'database_url'
    await flushPromises()
    const expected = ['postgresql://user', 'password@host:5432/database'].join(':')
    expect(wrapper.get('input.secret-input').attributes('placeholder')).toBe(expected)
  })
})
