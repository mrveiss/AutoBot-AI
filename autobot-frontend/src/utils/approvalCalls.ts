// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** One tool call an approval covers. The backend redacts the params before it sends them (`approval_card`). */
export interface ApprovalCall {
  tool?: string
  params?: Record<string, unknown>
}

/** The calls in an approval's metadata (#23376). An entry that is not an object still counts as a call. */
export function approvalCalls(metadata: Record<string, unknown> | undefined): ApprovalCall[] {
  const calls = metadata?.calls
  return Array.isArray(calls) ? calls.map((call) => (call && typeof call === 'object' ? call : {})) : []
}

/** One `tool {params}` line for a call; *unnamed* stands in for a tool without a name. */
export function approvalCallLine(call: ApprovalCall, unnamed: string): string {
  const tool = (call.tool ?? '').trim() || unnamed
  return call.params && Object.keys(call.params).length > 0 ? `${tool} ${JSON.stringify(call.params)}` : tool
}
