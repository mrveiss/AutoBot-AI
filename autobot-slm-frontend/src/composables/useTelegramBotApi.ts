// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The installation's Telegram bot on the main backend (api/telegram_bot.py, administrators only). The token is
 * only ever sent; the server never answers with it. Moved from the main app with its panel (#17813).
 */

import { createAutobotBackendClient } from '@/composables/useAutobotApi'

export type IngestMode = 'webhook' | 'polling'

export interface TelegramConfig {
  status: string
  webhook_url: string | null
  ingest_mode?: IngestMode | null
}

export interface TelegramConfigInput {
  bot_token: string
  webhook_url?: string
  ingest_mode: IngestMode
}

export function useTelegramBotApi() {
  const client = createAutobotBackendClient()

  async function getConfig(): Promise<TelegramConfig> {
    return await client.get('/telegram/config')
  }

  async function saveConfig(input: TelegramConfigInput): Promise<TelegramConfig> {
    return await client.post('/telegram/config', input)
  }

  return { getConfig, saveConfig }
}
