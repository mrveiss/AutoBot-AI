// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #18493: a settings save carries the version it read as If-Match; a stale one is a 409 that
// the caller can recognise, and a reload reads the current settings and their version.
import { describe, it, expect, afterEach, vi } from 'vitest';
import { isHttpError } from '@autobot/ui';

import { ApiClient } from '@/utils/ApiClient';

function json(body: unknown, init: { status?: number; headers?: Record<string, string> } = {}): Response {
  return new Response(JSON.stringify(body), {
    status: init.status ?? 200,
    headers: { 'content-type': 'application/json', ...init.headers },
  });
}

function sentHeaders(fetchMock: ReturnType<typeof vi.fn>, call: number): Record<string, string> {
  return (fetchMock.mock.calls[call][1] as RequestInit).headers as Record<string, string>;
}

describe('ApiClient settings version (#18493)', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('saves with the ETag it read as If-Match, then with the one the save returned', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json({ ui: { theme: 'light' } }, { headers: { ETag: '"v1"' } }))
      .mockResolvedValueOnce(json({ status: 'success' }, { headers: { ETag: '"v2"' } }))
      .mockResolvedValueOnce(json({ status: 'success' }, { headers: { ETag: '"v3"' } }));
    vi.stubGlobal('fetch', fetchMock);
    const client = new ApiClient();

    await client.getSettings();
    await client.saveSettings({ ui: { theme: 'dark' } });
    await client.saveSettings({ ui: { theme: 'blue' } });

    expect(sentHeaders(fetchMock, 1)['If-Match']).toBe('"v1"');
    expect(sentHeaders(fetchMock, 2)['If-Match']).toBe('"v2"');
  });

  it('a stale save rejects with an HttpError whose status is 409', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json({}, { headers: { ETag: '"v1"' } }))
      .mockResolvedValueOnce(json({ detail: { code: 'settings_version_conflict' } }, { status: 409 }));
    vi.stubGlobal('fetch', fetchMock);
    const client = new ApiClient();
    await client.getSettings();

    const refused = await client.saveSettings({ a: 1 }).catch((e: unknown) => e);

    expect(isHttpError(refused) && refused.status).toBe(409);
  });

  it('reloadSettings reads the settings again and adopts their version', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(json({ n: 1 }, { headers: { ETag: '"v1"' } }))
      .mockResolvedValueOnce(json({ n: 2 }, { headers: { ETag: '"v9"' } }))
      .mockResolvedValueOnce(json({ status: 'success' }, { headers: { ETag: '"v10"' } }));
    vi.stubGlobal('fetch', fetchMock);
    const client = new ApiClient();
    await client.getSettings();

    expect(await client.reloadSettings()).toEqual({ n: 2 });
    await client.saveSettings({ n: 3 });

    expect(sentHeaders(fetchMock, 2)['If-Match']).toBe('"v9"');
  });
});
