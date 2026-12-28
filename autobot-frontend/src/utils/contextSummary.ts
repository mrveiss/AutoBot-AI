// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The chat page's own context summary (#23911). It lives in a chat's message list to be shown, and is not part
 * of the history: it is never saved to the server, and a reload of the history does not drop it.
 */
type Message = { metadata?: Record<string, unknown> | null }

export function isContextSummary(message: Message): boolean {
  return message.metadata?.is_summary === true
}

/** The history alone: what the server holds, or is to be sent. */
export function withoutContextSummary<T extends Message>(messages: readonly T[]): T[] {
  return messages.filter((message) => !isContextSummary(message))
}

/**
 * *loaded* history with the summary that *local*, the same chat's list, holds: once, at the top. An empty
 * history is a cleared chat, which keeps no summary.
 */
export function keepContextSummary<T extends Message>(local: readonly T[], loaded: T[]): T[] {
  const held = local.find(isContextSummary)
  return held && loaded.length > 0 ? [held, ...withoutContextSummary(loaded)] : loaded
}
