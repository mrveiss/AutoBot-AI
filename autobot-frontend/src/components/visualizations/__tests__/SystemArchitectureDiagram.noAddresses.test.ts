// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The architecture diagram names its components and shows no server address (#16258).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import SystemArchitectureDiagram from '../SystemArchitectureDiagram.vue'

const i18n = createI18n({ legacy: false, locale: 'en', messages: { en } })
const { host, port } = en.visualizations.systemArchitecture

describe('SystemArchitectureDiagram (#16258)', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } })))
  })
  afterEach(() => vi.unstubAllGlobals())

  it('no component details carry a host row', async () => {
    const wrapper = mount(SystemArchitectureDiagram, {
      props: { autoRefresh: false },
      global: { plugins: [i18n], stubs: { apexchart: true, VueApexCharts: true, Icon: true } },
    })
    await vi.waitFor(() => expect(wrapper.findAll('g.component').length).toBeGreaterThan(5))
    const nodes = wrapper.findAll('g.component')
    const labels: string[] = []
    for (const node of nodes) {
      await node.trigger('click')
      labels.push(...wrapper.findAll('.details-panel label').map((l) => l.text()))
    }

    expect(labels).toContain(port)
    expect(labels).not.toContain(host)
  })
})
