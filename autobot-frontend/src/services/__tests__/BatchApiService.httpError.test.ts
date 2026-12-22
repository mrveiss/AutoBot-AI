// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** #23023: a failed batch call shows users translated text, but the developer log keeps the HttpError's status and detail. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { HttpError } from '@autobot/ui';
import type { ApiClient } from '@/utils/ApiClient';

const warn = vi.hoisted(() => vi.fn());

vi.mock('@/utils/debugUtils', async importOriginal => {
  const actual = await importOriginal<typeof import('@/utils/debugUtils')>();
  return { ...actual, createLogger: () => ({ debug: vi.fn(), info: vi.fn(), warn, error: vi.fn() }) };
});

import { BatchApiService } from '@/services/BatchApiService';

function failingClient(error: Error) {
  return {
    call: vi.fn().mockRejectedValue(error),
    get: vi.fn().mockRejectedValue(error),
    post: vi.fn().mockRejectedValue(error),
    put: vi.fn(),
    delete: vi.fn(),
  } as unknown as ApiClient;
}

describe('BatchApiService logs an HttpError with its status (#23023)', () => {
  beforeEach(() => {
    warn.mockClear();
  });

  it('the batch-load failure keeps status and details in the warn call, not the user text', async () => {
    const error = new HttpError(500, 'boom', { detail: 'store down' });
    const out = await new BatchApiService(failingClient(error)).batchRequests([{ endpoint: '/api/a', method: 'GET' }]);
    expect(out[0].error).not.toMatch(/^HTTP 500/);
    expect(warn).toHaveBeenCalledWith(
      'Batch load failed:',
      expect.objectContaining({ status: 500, details: { detail: 'store down' } })
    );
  });

  it('a direct request failure keeps the status in the warn call', async () => {
    const error = new HttpError(503, 'down');
    const out = await new BatchApiService(failingClient(error)).batchRequests([{ endpoint: '/api/a', method: 'POST' }]);
    expect(out[0].success).toBe(false);
    expect(warn).toHaveBeenCalledWith(
      'Failed request POST /api/a:',
      expect.objectContaining({ status: 503 })
    );
  });
});
