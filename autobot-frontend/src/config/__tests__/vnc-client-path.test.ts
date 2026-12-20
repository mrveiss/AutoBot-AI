// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #23392: every URL that ends in the noVNC client page reads VNC_CLIENT_PATH, and the desktop
 * load timeout reads its env; an override must reach each builder, the default must stay /vnc.html.
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

const OVERRIDE = '/novnc/custom-client.html'

async function loadBuilders() {
  vi.resetModules()
  const ssot = await import('@/config/ssot-config')
  const network = await import('@/constants/network')
  const defaults = await import('@/config/defaults.js')
  const appConfig = await import('@/config/AppConfig.js')
  const vnc = await import('@/config/vnc-client')
  return { ssot, network, defaults, appConfig, vnc }
}

async function allUrls() {
  const { ssot, network, defaults, appConfig, vnc } = await loadBuilders()
  const self = {
    config: { services: { vnc: { desktop: {} } } },
    serviceDiscovery: { getServiceUrl: async () => 'https://backend.example.test' },
    log: () => {},
  }
  return {
    vnc,
    urls: {
      ssotVncUrl: ssot.getConfig().vncUrl,
      vncLocal: network.ServiceURLs.VNC_LOCAL,
      defaultVncUrl: defaults.buildDefaultVncUrl('desktop', { host: 'box.example.test', port: 6081 }),
      proxyVncUrl: await appConfig.AppConfigService.prototype.getVncUrl.call(self, 'desktop'),
    },
  }
}

afterEach(() => {
  vi.unstubAllEnvs()
  vi.resetModules()
})

describe('VITE_VNC_CLIENT_PATH reaches every URL builder', () => {
  it('uses the overridden path in each builder', async () => {
    vi.stubEnv('VITE_VNC_CLIENT_PATH', OVERRIDE)
    const { vnc, urls } = await allUrls()
    expect(vnc.VNC_CLIENT_PATH).toBe(OVERRIDE)
    expect(urls.ssotVncUrl).toContain(`${OVERRIDE}`)
    expect(urls.vncLocal).toMatch(new RegExp(`${OVERRIDE}$`))
    expect(urls.defaultVncUrl).toContain(`box.example.test:6081${OVERRIDE}?`)
    const { proxyVncUrl, ...upstream } = urls
    for (const url of Object.values(upstream)) expect(url).not.toContain('/vnc.html')
    // Contrast: the backend proxy route is AutoBot's own public URL and stays fixed (api/vnc_proxy.py, #22144).
    expect(proxyVncUrl).toContain('/api/vnc-proxy/desktop/vnc.html?')
    expect(proxyVncUrl).not.toContain(OVERRIDE)
  })

  it('builds a well-formed URL from a slash-less override (#23447)', async () => {
    vi.stubEnv('VITE_VNC_CLIENT_PATH', 'vnc.html')
    const { vnc, urls } = await allUrls()
    expect(vnc.VNC_CLIENT_PATH).toBe('/vnc.html')
    expect(urls.defaultVncUrl).toContain('box.example.test:6081/vnc.html?')
    expect(urls.vncLocal).toMatch(/:\d+\/vnc\.html$/)
    for (const url of Object.values(urls)) expect(url).not.toMatch(/:\d+vnc\.html/)
  })

  it('keeps /vnc.html in each builder when unset (contrast)', async () => {
    vi.stubEnv('VITE_VNC_CLIENT_PATH', '')
    const { vnc, urls } = await allUrls()
    expect(vnc.VNC_CLIENT_PATH).toBe('/vnc.html')
    for (const url of Object.values(urls)) expect(url).toContain('/vnc.html')
  })
})

describe('VNC_LOAD_TIMEOUT_MS', () => {
  it('defaults to 15000 ms', async () => {
    vi.stubEnv('VITE_VNC_LOAD_TIMEOUT_MS', '')
    vi.resetModules()
    expect((await import('@/config/vnc-client')).VNC_LOAD_TIMEOUT_MS).toBe(15000)
  })

  it('reads VITE_VNC_LOAD_TIMEOUT_MS', async () => {
    vi.stubEnv('VITE_VNC_LOAD_TIMEOUT_MS', '42000')
    vi.resetModules()
    expect((await import('@/config/vnc-client')).VNC_LOAD_TIMEOUT_MS).toBe(42000)
  })
})
