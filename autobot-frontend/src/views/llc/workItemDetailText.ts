// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// How the work item panel writes a comment body and marks an artifact's type.
import { ownValue } from '@autobot/ui'

export function renderMarkdown(text: string) {
  return text
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\*(.+?)\*/g, '<em>$1</em>')
    .replace(/`(.+?)`/g, '<code>$1</code>')
    .replace(/\n/g, '<br>')
}

export function artifactIcon(type: string) {
  const icons: Record<string, string> = {
    document: '📄', code: '💻', image: '🖼️', video: '🎥', data: '📊', link: '🔗',
  }
  return ownValue(icons, type, '📎')
}
