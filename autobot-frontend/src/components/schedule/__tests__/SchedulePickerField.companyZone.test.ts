// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #18432: a new schedule starts with the company's zone; a stored one keeps its own.

import { describe, it, expect, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

vi.mock('@/plugins/api', () => ({
  useApiClient: () => ({
    get: vi.fn().mockResolvedValue({ timezone: 'Europe/Riga', can_edit: false }),
    post: vi.fn().mockRejectedValue(new Error('unavailable')),
  }),
}))

import SchedulePickerField from '../SchedulePickerField.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })

async function emitted(modelValue: { kind: 'cron'; timezone: string; cron: string } | null) {
  const wrapper = mount(SchedulePickerField, { props: { modelValue, companyId: 'c1' }, global: { plugins: [i18n] } })
  await flushPromises()
  return wrapper.emitted('update:modelValue') ?? []
}

describe('SchedulePickerField company zone', () => {
  it('starts a new schedule in the company zone', async () => {
    expect((await emitted(null))[0]).toEqual([expect.objectContaining({ timezone: 'Europe/Riga' })])
  })
  it('leaves a stored schedule in its own zone', async () => {
    expect(await emitted({ kind: 'cron', timezone: 'UTC', cron: '0 9 * * *' })).toEqual([])
  })
})
