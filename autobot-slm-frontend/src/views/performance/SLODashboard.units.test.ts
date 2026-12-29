// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #24112: the form offers the units that belong to the chosen metric, and sends no other one. */

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import en from '@/locales/en.json'
import SLODashboard from './SLODashboard.vue'

const { createSLO } = vi.hoisted(() => ({ createSLO: vi.fn() }))

vi.mock('@/composables/usePerformanceMonitoring', () => ({
  usePerformanceMonitoring: () => ({
    slos: ref([]),
    loading: ref(false),
    error: ref(null),
    fetchSLOs: () => undefined,
    createSLO,
  }),
}))

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const Modal = { template: '<div><slot /></div>' }

function openForm() {
  const page = mount(SLODashboard, { global: { plugins: [i18n], stubs: { BaseModal: Modal } } })
  const [metric, unit] = page.get('#slo-create-form').findAll('select')
  const units = () => unit.findAll('option').map((option) => option.text())
  return { page, metric, unit, units }
}

describe('the units of an SLO', () => {
  beforeEach(() => {
    createSLO.mockResolvedValue(null)
  })

  it.each([
    ['latency', ['ms', 's']],
    ['error_rate', ['%']],
    ['throughput', ['req/min']],
    ['availability', ['%']],
  ])('%s', async (metricType, expected) => {
    const { metric, units } = openForm()
    await metric.setValue(metricType)
    expect(units()).toEqual(expected)
  })

  it('a unit chosen for the metric before is not sent with the new one', async () => {
    const { page, metric, unit } = openForm()
    await unit.setValue('s')
    await metric.setValue('throughput')
    await page.get('#slo-create-form').trigger('submit')
    expect(createSLO).toHaveBeenCalledWith(expect.objectContaining({ metric_type: 'throughput', threshold_unit: 'rpm' }))
  })
})
