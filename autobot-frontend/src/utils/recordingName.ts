// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * *base* with the extension of what the recorder made: not every browser records WebM, and the server refuses a
 * recording that is not what its name says (#17993). A type that is not listed gets no extension, so it claims nothing.
 */
export function recordingName(base: string, type: string): string {
  const kind = /^audio\/(webm|mp4|ogg|wav)\b/.exec(type)?.[1]
  return kind ? `${base}.${kind}` : base
}
