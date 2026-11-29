// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { afterEach, describe, expect, it, vi } from 'vitest';
import ServiceDiscovery from '../ServiceDiscovery.js';

// #22613: /api/health and /api/system/health serve GET only; HEAD is a 405.
describe('ServiceDiscovery.testConnectivity probes', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  async function probeOf(serviceUrl: string, name: string) {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, status: 200, statusText: 'OK' });
    vi.stubGlobal('fetch', fetchMock);
    const sd = new ServiceDiscovery();
    vi.spyOn(sd, 'getServiceUrl').mockResolvedValue(serviceUrl);
    await sd.testConnectivity(name, 1000);
    return fetchMock.mock.calls[0];
  }

  it('probes the backend proxy-mode health route with GET', async () => {
    const [url, init] = await probeOf('', 'backend');
    expect(String(url)).toMatch(/\/health$/);
    expect(init.method).toBe('GET');
  });

  it('probes a candidate host system health route with GET', async () => {
    const [url, init] = await probeOf('http://host.invalid', 'redis');
    expect(String(url)).toMatch(/^http:\/\/host\.invalid.*\/system\/health$/);
    expect(init.method).toBe('GET');
  });
});
