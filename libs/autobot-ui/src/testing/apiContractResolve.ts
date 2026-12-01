// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Static resolution of a URL expression to a string (#22613).
 *
 * Follows string and template literals, `+` concatenation, same-file `const` strings
 * and the base-URL helpers. A part it cannot know (a variable, a call result) becomes
 * the placeholder `{p}`; an expression it cannot resolve at all returns `null`.
 */

import type { TsApi, TsNode } from './apiContractTypes'

/** A runtime-built segment. A call's `{p}` matches only a route parameter. */
export const PLACEHOLDER = '{p}'

/** The API root every base helper resolves to (the app proxies it to its backend). */
export const API_ROOT = '/api'

/** Base-URL helpers and what they resolve to; `getBackendUrl()` is the empty (same-origin) base. */
const BASE_HELPERS: ReadonlyMap<string, string> = new Map([
  ['getApiBase', API_ROOT],
  ['getSlmApiBase', API_ROOT],
  ['getBackendUrl', ''],
])

const MAX_DEPTH = 6

export interface ResolveCtx {
  ts: TsApi
  /** Same-file `const` declarations by name. A name declared more than once is ambiguous. */
  consts: Map<string, TsNode[]>
  /** Names also declared as parameters, `let`/`var` or loop bindings: never resolved. */
  shadowed: Set<string>
}

/** Every name bound by a destructuring pattern (`{ a, b: [c] }`). */
function addBindingNames(ts: TsApi, name: TsNode, into: Set<string>): void {
  if (name.kind === ts.SyntaxKind.Identifier) {
    if (name.text) into.add(name.text)
    return
  }
  for (const element of name.elements ?? []) if (element.name) addBindingNames(ts, element.name, into)
}

/** Collect same-file consts and the names that make a const ambiguous. */
export function collectConsts(ts: TsApi, sourceFile: TsNode): Pick<ResolveCtx, 'consts' | 'shadowed'> {
  const k = ts.SyntaxKind
  const consts = new Map<string, TsNode[]>()
  const shadowed = new Set<string>()
  const visit = (node: TsNode): void => {
    const name = node.name
    const declares = node.kind === k.Parameter || node.kind === k.VariableDeclaration
    if (name && declares && name.kind !== k.Identifier) addBindingNames(ts, name, shadowed)
    if (name && name.kind === k.Identifier && name.text) {
      if (node.kind === k.Parameter) shadowed.add(name.text)
      if (node.kind === k.VariableDeclaration) {
        const isConst = node.parent !== undefined && (node.parent.flags & ts.NodeFlags.Const) !== 0
        if (isConst && node.initializer) consts.set(name.text, [...(consts.get(name.text) ?? []), node.initializer])
        else shadowed.add(name.text)
      }
    }
    ts.forEachChild(node, visit)
  }
  visit(sourceFile)
  return { consts, shadowed }
}

function resolveTemplate(ctx: ResolveCtx, node: TsNode, depth: number): string {
  let out = node.head?.text ?? ''
  for (const span of node.templateSpans ?? []) {
    out += (span.expression ? resolveString(ctx, span.expression, depth + 1) : null) ?? PLACEHOLDER
    out += span.literal?.text ?? ''
  }
  return out
}

function resolveConcat(ctx: ResolveCtx, node: TsNode, depth: number): string | null {
  const left = node.left ? resolveString(ctx, node.left, depth + 1) : null
  const right = node.right ? resolveString(ctx, node.right, depth + 1) : null
  if (left === null && right === null) return null
  return (left ?? PLACEHOLDER) + (right ?? PLACEHOLDER)
}

function resolveIdentifier(ctx: ResolveCtx, node: TsNode, depth: number): string | null {
  const name = node.text ?? ''
  const decls = ctx.consts.get(name)
  if (!decls || decls.length !== 1 || ctx.shadowed.has(name)) return null
  return resolveString(ctx, decls[0], depth + 1)
}

function resolveBaseHelper(node: TsNode, kinds: Record<string, number>): string | null {
  const callee = node.expression
  if (!callee) return null
  const name = callee.kind === kinds.Identifier ? callee.text : callee.name?.text
  return (name !== undefined ? BASE_HELPERS.get(name) : undefined) ?? null
}

const WRAPPER_KINDS = [
  'ParenthesizedExpression',
  'AsExpression',
  'NonNullExpression',
  'TypeAssertionExpression',
  'SatisfiesExpression',
]

/** Resolve an expression to a string with `{p}` for unknown parts, or `null` when not a string. */
export function resolveString(ctx: ResolveCtx, node: TsNode, depth = 0): string | null {
  const k = ctx.ts.SyntaxKind
  if (depth > MAX_DEPTH) return null
  if (node.kind === k.StringLiteral || node.kind === k.NoSubstitutionTemplateLiteral) return node.text ?? ''
  if (node.kind === k.TemplateExpression) return resolveTemplate(ctx, node, depth)
  if (node.kind === k.BinaryExpression && node.operatorToken?.kind === k.PlusToken) {
    return resolveConcat(ctx, node, depth)
  }
  if (node.kind === k.Identifier) return resolveIdentifier(ctx, node, depth)
  if (node.kind === k.CallExpression) return resolveBaseHelper(node, k)
  if (node.expression && WRAPPER_KINDS.some((kind) => k[kind] === node.kind)) {
    return resolveString(ctx, node.expression, depth + 1)
  }
  return null
}
