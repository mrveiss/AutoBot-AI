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
