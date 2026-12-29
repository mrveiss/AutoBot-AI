// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24161: deleting a chat names its file action, waits long enough for a transfer, and passes the refusal on.
import { HttpError } from '@autobot/ui'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/utils/ApiClient', () => ({ default: { call: vi.fn() } }))
vi.mock('@/config/AppConfig.js', () => ({ default: { getTimeout: vi.fn(() => 300000) } }))

import apiClient from '@/utils/ApiClient'
import { chatFilesKept } from '@/utils/chatFilesKept'
import { ChatRepository } from '../ChatRepository'

const ROUTE = '/api/chat/sessions/{session_id}'

describe('ChatRepository.deleteChat (#24161)', () => {
  beforeEach(() => {
    vi.mocked(apiClient.call).mockReset()
  })

  it('sends the file action and its options, and waits as long as an upload for a transfer', async () => {
    const answer = { success: true, data: { deleted: true } }
    vi.mocked(apiClient.call).mockResolvedValue(answer as never)

    await expect(new ChatRepository().deleteChat('c1', 'transfer_shared', { target_path: 'a/b' })).resolves.toEqual(answer)

    expect(apiClient.call).toHaveBeenCalledWith('delete', ROUTE, {
      path: { session_id: 'c1' },
      query: { file_action: 'transfer_shared', file_options: '{"target_path":"a/b"}' },
      timeout: 300000,
    })
  })

  it('sends no file options and keeps the usual time limit for a plain delete', async () => {
    vi.mocked(apiClient.call).mockResolvedValue({ success: true } as never)

    await new ChatRepository().deleteChat('c1')

    expect(apiClient.call).toHaveBeenCalledWith('delete', ROUTE, {
      path: { session_id: 'c1' },
      query: { file_action: undefined, file_options: undefined },
      timeout: 60000,
    })
  })

  it('rethrows a refusal with the names of the kept files', async () => {
    const detail = { code: 'chat_files_kept', files: ['one.txt'], originals_kept: ['two.txt'] }
    vi.mocked(apiClient.call).mockRejectedValue(new HttpError(409, 'Conflict', { detail }))

    const error = await new ChatRepository().deleteChat('c1', 'transfer_kb').catch((e: unknown) => e)

    expect(chatFilesKept(error)).toEqual({ files: ['one.txt'], originalsKept: ['two.txt'] })
    expect(chatFilesKept(new HttpError(500, 'Error'))).toBeNull()
  })
})
