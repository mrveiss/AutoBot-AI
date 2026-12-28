// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Compact display of a `command_output` tool message (#23512).
 *
 * Scraped page text arrives with layout padding: long runs of spaces and stacks of blank lines.
 * The chat formatter turns every newline into a `<br>`, so the padding rendered as a tall blank
 * bubble. Padding is collapsed here, before formatting; ordinary column alignment survives.
 */

/** A run of this many spaces or tabs is layout padding, not alignment, and becomes one space. */
export const TOOL_OUTPUT_PADDING_RUN = 8

/** Output longer than this many characters is folded into an expandable section. */
export const TOOL_OUTPUT_COLLAPSE_CHARS = 600

/** The backend message type of a tool's output. */
export const TOOL_OUTPUT_TYPE = 'command_output'

const PADDING_RE = new RegExp(`[ \\t]{${TOOL_OUTPUT_PADDING_RUN},}`, 'g')

export function compactToolOutput(raw: string): string {
  return (raw || '')
    .replace(PADDING_RE, ' ')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim()
}

export function isLongToolOutput(compact: string): boolean {
  return compact.length > TOOL_OUTPUT_COLLAPSE_CHARS
}

/**
 * A tool-output message, whether loaded with its backend type or streamed: stream ingestion maps
 * the type to a display type, so the backend type rides in `metadata.source_type` (#23512).
 */
export function isToolOutputMessage(message: { type?: string; metadata?: Record<string, unknown> }): boolean {
  return message.type === TOOL_OUTPUT_TYPE || message.metadata?.source_type === TOOL_OUTPUT_TYPE
}
