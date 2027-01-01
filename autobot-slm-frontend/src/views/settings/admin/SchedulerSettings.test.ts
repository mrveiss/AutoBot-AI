// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #17813: the background scheduler switches in the SLM, against the main backend's /admin/schedulers.

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseSwitch, HttpError } from '@autobot/ui'
import en from '@/locales/en.json'
import { backendClient } from '@/testing/mockAutobotBackendClient'

vi.mock('@/utils/ApiClient', async (importOriginal) =>
  (await import('@/testing/mockAutobotBackendClient')).withMockedBackendClient(importOriginal),
)

import SchedulerSettings from './SchedulerSettings.vue'

const i18n = createI18n({ legacy: true, locale: 'en', fallbackLocale: 'en', messages: { en } })
const job = () => ({
  name: 'Backup Job', enabled: false, default_enabled: false, override_active: false,
  runtime: 'loop', description: 'd', inert_reason: null,
})
let wrapper: VueWrapper

async function open() {
  wrapper = mount(SchedulerSettings, { global: { plugins: [i18n] } })
  await flushPromises()
}
const at = (id: string) => wrapper.find(`[data-testid="${id}"]`)
async function flip() {
  await wrapper.findComponent(BaseSwitch).trigger('click')
  await flushPromises()
}

describe('SchedulerSettings (#17813)', () => {
  beforeEach(() => {
    backendClient.get.mockReset().mockImplementation(async () => ({ schedulers: [job()] }))
    backendClient.put.mockReset()
  })
  afterEach(() => wrapper.unmount())

  it('lists the jobs and stores a switch', async () => {
    backendClient.put.mockResolvedValue({ name: 'Backup Job', enabled: true, override_active: true })
    await open()
    await flip()
    expect(backendClient.get).toHaveBeenCalledWith('/admin/schedulers')
    expect(backendClient.put).toHaveBeenCalledWith('/admin/schedulers/Backup%20Job', { enabled: true })
    expect(wrapper.text()).toContain(en.settings.schedulers.overridden)
  })

  it('keeps the failure on screen after reading the stored state again', async () => {
    backendClient.put.mockRejectedValue(HttpError.withDetail(503, 'Error', 'could not persist'))
    await open()
    await flip()
    expect(backendClient.get).toHaveBeenCalledTimes(2)
    expect(at('scheduler-change-failed').text()).toContain('could not persist')
    expect(wrapper.findComponent(BaseSwitch).props('modelValue')).toBe(false)
  })

  it('does not let a list asked for before a change replace it', async () => {
    const list = (otherOn: boolean) => ({ schedulers: [job(), { ...job(), name: 'Other Job', enabled: otherOn }] })
    const answers: Array<(reply: unknown) => void> = []
    let failJob: (reason: unknown) => void = () => {}
    let passOther: (reply: unknown) => void = () => {}
    backendClient.get.mockResolvedValueOnce(list(false))
    backendClient.get.mockImplementationOnce(() => new Promise((resolve) => answers.push(resolve)))
    backendClient.get.mockResolvedValue(list(true))
    backendClient.put.mockImplementationOnce(() => new Promise((_, reject) => (failJob = reject)))
    backendClient.put.mockImplementationOnce(() => new Promise((resolve) => (passOther = resolve)))
    await open()
    const switches = () => wrapper.findAllComponents(BaseSwitch)
    await switches()[0]!.trigger('click')
    await switches()[1]!.trigger('click')
    failJob(HttpError.withDetail(503, 'Error', 'could not persist'))
    await flushPromises() // the reload after the failure is now waiting
    passOther({ name: 'Other Job', enabled: true, override_active: true })
    await flushPromises()
    answers[0]!(list(false)) // the older list, from before the change
    await flushPromises()
    expect(switches()[1]!.props('modelValue')).toBe(true)
  })

  it('keeps each switch locked until its own request ends', async () => {
    backendClient.get.mockImplementation(async () => ({ schedulers: [job(), { ...job(), name: 'Other Job' }] }))
    const answers: Array<(reply: unknown) => void> = []
    backendClient.put.mockImplementation(() => new Promise((resolve) => answers.push(resolve)))
    await open()
    const switches = () => wrapper.findAllComponents(BaseSwitch)
    await switches()[0]!.trigger('click')
    await switches()[1]!.trigger('click')
    expect(switches().map((entry) => entry.props('disabled'))).toEqual([true, true])
    answers[1]!({ name: 'Other Job', enabled: true, override_active: true })
    await flushPromises()
    expect(switches().map((entry) => entry.props('disabled'))).toEqual([true, false])
  })

  it('a list that cannot be read is an error, not "no schedulers"', async () => {
    backendClient.get.mockRejectedValue(HttpError.withDetail(403, 'Forbidden', 'administrators only'))
    await open()
    expect(at('schedulers-failed').text()).toContain('administrators only')
    expect(wrapper.text()).not.toContain(en.settings.schedulers.empty)
  })
})
