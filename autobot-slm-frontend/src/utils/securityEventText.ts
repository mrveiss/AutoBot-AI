// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The words of a security event (#17551).
 *
 * The backend writes an English title and description with every event. An event type that has its own
 * entry under `securityView.eventTypes` is worded there instead, so the text can be translated.
 */

import type { SecurityEventResponse } from '@/types/slm'

type Translate = (key: string, values: Record<string, string>) => string
type EventWords = Pick<
  SecurityEventResponse,
  'event_type' | 'title' | 'description' | 'target_node_id' | 'target_resource'
>

export function securityEventText(
  event: EventWords,
  part: 'title' | 'description',
  t: Translate,
  te: (key: string) => boolean,
): string {
  const key = `securityView.eventTypes.${event.event_type}.${part}`
  if (!te(key)) return event[part] ?? ''
  const port = event.target_resource?.split(':').pop() ?? ''
  return t(key, { node: event.target_node_id ?? '', port })
}
