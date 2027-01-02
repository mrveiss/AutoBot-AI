// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The import tree lists only its most connected files (#24473). This keeps, beside each list
 * read from a response body, how many files the server said there are.
 */

import { toRaw } from 'vue'
import type { ImportTreeNode } from './analyticsTypes'

const totals = new WeakMap<ImportTreeNode[], number>()

/** The list of a task result or cached body, or `undefined` when the body holds none. */
export function readImportTree(body: unknown): ImportTreeNode[] | undefined {
  const { status, import_tree, summary } = body as {
    status?: string
    import_tree?: ImportTreeNode[]
    summary?: { total_files?: number }
  }
  if (status !== 'success' || !import_tree) return undefined
  // Keyed by the raw list: a task result may hand over a reactive one (#24541).
  totals.set(toRaw(import_tree), summary?.total_files ?? import_tree.length)
  return import_tree
}

/** How many files there are, for a list that may hold only some of them. */
export function importTreeTotal(listed: ImportTreeNode[]): number {
  return totals.get(toRaw(listed)) ?? listed.length
}
