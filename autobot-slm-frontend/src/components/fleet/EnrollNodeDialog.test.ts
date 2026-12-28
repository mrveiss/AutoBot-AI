// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #12485: enrolling or recovering a node can take a fresh SSH password, and says how it ended. */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { HttpError, TOAST_INJECT_KEY } from '@autobot/ui'
import i18n from '@/i18n'
import en from '@/locales/en.json'

const { enrollNode, showToast } = vi.hoisted(() => ({ enrollNode: vi.fn(), showToast: vi.fn() }))

vi.mock('@/stores/fleet', () => ({ useFleetStore: () => ({ enrollNode }) }))

import EnrollNodeDialog from './EnrollNodeDialog.vue'

const texts = en.fleet.enrollNodeDialog
/** What the client throws for a refusal: the server's reason is in the body, not in the message. */
const refusal = (detail: string) => new HttpError(400, undefined, { detail })
const named = (text: string, message = '') => text.replace('{hostname}', 'worker-1').replace('{message}', message)

function mountDialog(status = 'offline') {
  return mount(EnrollNodeDialog, {
    props: { node: { node_id: 'node-1', hostname: 'worker-1', status } },
    global: {
      plugins: [i18n],
      stubs: { teleport: true },
      provide: { [TOAST_INJECT_KEY as symbol]: { showToast } },
    },
  })
}

describe('EnrollNodeDialog (#12485)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    enrollNode.mockResolvedValue(undefined)
  })

  it('sends the password that was entered, and closes when the node is enrolled', async () => {
    const wrapper = mountDialog()
    await wrapper.find('input[type="password"]').setValue('fresh password')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(enrollNode).toHaveBeenCalledWith('node-1', 'fresh password')
    expect(showToast).toHaveBeenCalledWith(named(texts.done), 'success')
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('sends no password when the field is empty, so that the stored one is used', async () => {
    const wrapper = mountDialog()
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(enrollNode).toHaveBeenCalledWith('node-1', undefined)
  })

  it('stays open and shows why enrolling failed', async () => {
    enrollNode.mockRejectedValue(refusal('Cannot enroll node in status: online'))
    const wrapper = mountDialog()
    await wrapper.find('form').trigger('submit')

    const expected = named(texts.failed, 'Cannot enroll node in status: online')
    await vi.waitFor(() => expect(wrapper.text()).toContain(expected))
    expect(wrapper.emitted('close')).toBeUndefined()
    expect(showToast).not.toHaveBeenCalled()
  })

  it.each([
    ['a time limit of the client', new Error('Request timeout after 300000ms')],
    ['a time limit of the gateway', new HttpError(504)],
  ])('does not call the run failed after %s', async (_what, err) => {
    enrollNode.mockRejectedValue(err)
    const wrapper = mountDialog()
    await wrapper.find('form').trigger('submit')

    await vi.waitFor(() => expect(wrapper.text()).toContain(named(texts.noAnswer)))
  })

  it('says a failure in a toast when it was closed meanwhile', async () => {
    let fail: (err: Error) => void = () => {}
    enrollNode.mockReturnValue(new Promise((_resolve, reject) => { fail = reject }))
    const wrapper = mountDialog()
    await wrapper.find('form').trigger('submit')
    expect(wrapper.text()).toContain(texts.running)

    wrapper.unmount()
    fail(refusal('Node enrollment failed'))
    await flushPromises()

    expect(showToast).toHaveBeenCalledWith(named(texts.failed, 'Node enrollment failed'), 'error')
  })

  it.each([
    ['pending', texts.enrollTitle],
    ['offline', texts.recoverTitle],
  ])('names what is done for a node that is %s', (status, title) => {
    expect(mountDialog(status).text()).toContain(named(title))
  })
})
