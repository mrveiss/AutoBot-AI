// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Structural types for the frontend API-contract guard (#22613).
 *
 * The kit has no `node_modules`, so it cannot import `typescript` or `vue/compiler-sfc`
 * itself. Each consuming spec imports them from its own app and passes them in, typed
 * through the minimal structural interfaces below (the real modules are cast to them).
 */

/** The subset of a TypeScript AST node the extractor reads. */
export interface TsNode {
  kind: number
  flags: number
  text?: string
  parent?: TsNode
  expression?: TsNode
  arguments?: readonly TsNode[]
  name?: TsNode
  argumentExpression?: TsNode
  left?: TsNode
  right?: TsNode
  operatorToken?: TsNode
  head?: TsNode
  templateSpans?: readonly TsNode[]
  literal?: TsNode
  properties?: readonly TsNode[]
  /** Elements of an object/array binding pattern. */
  elements?: readonly TsNode[]
  initializer?: TsNode
  getStart(sourceFile?: TsNode): number
  getText(sourceFile?: TsNode): string
}

/** The subset of the `typescript` module the extractor calls. */
export interface TsApi {
  SyntaxKind: Record<string, number>
  NodeFlags: Record<string, number>
  ScriptTarget: Record<string, number>
  ScriptKind: Record<string, number>
  createSourceFile(
    fileName: string,
    text: string,
    languageVersion: number,
    setParentNodes: boolean,
    scriptKind: number,
  ): TsNode
  forEachChild(node: TsNode, callback: (child: TsNode) => unknown): unknown
  getLineAndCharacterOfPosition(sourceFile: TsNode, pos: number): { line: number; character: number }
}

/** A `<script>` / `<script setup>` block of a single-file component. */
export interface SfcBlock {
  content: string
  loc: { start: { line: number } }
}

/** The subset of `parse` from `vue/compiler-sfc` the extractor calls. */
export type SfcParse = (
  source: string,
  options?: { filename?: string },
) => { descriptor: { script: SfcBlock | null; scriptSetup: SfcBlock | null } }

/** The two parsers a spec injects. */
export interface Parsers {
  ts: TsApi
  parseSfc: SfcParse
}

/** Which generated api.ts a call is checked against. */
export type TableName = 'main' | 'slm'

/** One HTTP call found in source, with its path normalised (`{p}` = a runtime-built segment). */
export interface CallSite {
  file: string
  line: number
  method: string
  path: string
  receiver: string
  argText: string
  kind: 'client' | 'fetch'
}

/** A call whose path could not be resolved statically (counted, never silently skipped). */
export interface UnresolvedSite {
  file: string
  line: number
  text: string
}

export interface Extraction {
  calls: CallSite[]
  unresolved: UnresolvedSite[]
}

/** One entry of the shrink-only frozen list: a call waiting on a backend route or a decision. */
export interface FrozenEntry {
  /** Path relative to the app's `src/`. */
  file: string
  method: string
  /** Normalised path as the guard reports it (`{p}` for a runtime segment). */
  path: string
  /** Home issue or fixing PR, e.g. `#18747` or `PR #22624`. */
  home: string
}
