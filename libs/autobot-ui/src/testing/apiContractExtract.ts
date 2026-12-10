// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Extract every HTTP call (path and method) from a frontend source file (#22613).
 *
 * Source files are parsed with the TypeScript compiler API; a `.vue` file is parsed with
 * the SFC parser and each `<script>` block is walked, so comments and strings are never
 * mistaken for calls. Template expressions are not scanned.
 */

import { API_ROOT, PLACEHOLDER, collectConsts, resolveString, type ResolveCtx } from './apiContractResolve'
import type { CallSite, Extraction, Parsers, SfcBlock, TsNode } from './apiContractTypes'

const VERBS = new Set(['get', 'post', 'put', 'patch', 'delete', 'head', 'options'])
const OPTION_METHOD_CALLS = new Set(['rawRequest', 'request', 'fetchApi'])
const FETCH_NAMES = new Set(['fetch', 'fetchWithAuth'])
const FETCH_HOSTS = new Set(['window', 'globalThis'])
/** Receiver names that are HTTP clients; an unresolvable path on one is counted, not skipped. */
const API_RECEIVER = /^(this|api|http|apiService|[A-Za-z]*[Cc]lient|use(Api|AutobotApi|SlmApi)\w*)$/
/** A method it cannot read statically is checked on path only. */
export const ANY_METHOD = 'any'

interface Located {
  method: string
  pathArg: TsNode | undefined
  kind: CallSite['kind']
}

/** Name of the object a call is made on (`this.apiClient.get` -> `apiClient`). */
export function receiverName(ts: Parsers['ts'], node: TsNode | undefined): string {
  const k = ts.SyntaxKind
  if (!node) return ''
  if (node.kind === k.Identifier) return node.text ?? ''
  if (node.kind === k.ThisKeyword) return 'this'
  if (node.kind === k.PropertyAccessExpression) return node.name?.text ?? ''
  if (node.kind === k.CallExpression) return receiverName(ts, node.expression)
  return ''
}

/** The static name of a property key; a computed key is resolved, `null` when it cannot be. */
function keyName(ctx: ResolveCtx, name: TsNode | undefined): string | null {
  if (name?.kind !== ctx.ts.SyntaxKind.ComputedPropertyName) return name?.text ?? ''
  const key = name.expression ? resolveString(ctx, name.expression) : null
  return key !== null && !key.includes(PLACEHOLDER) ? key : null
}

/** A `method() {}` / `get method() {}` member: its value is code, so the method is unknown. */
function isMethodMember(ctx: ResolveCtx, prop: TsNode): boolean {
  const k = ctx.ts.SyntaxKind
  if (![k.GetAccessor, k.SetAccessor, k.MethodDeclaration].includes(prop.kind)) return false
  const key = keyName(ctx, prop.name)
  return key === null || key === 'method'
}

/** The method an options object ends up with: a later spread or `method` overrides an earlier one. */
function methodOfProps(ctx: ResolveCtx, props: readonly TsNode[], start: string): string {
  const k = ctx.ts.SyntaxKind
  let method = start
  for (const prop of props) {
    if (prop.kind === k.SpreadAssignment) {
      const inner = prop.expression
      const literal = inner?.kind === k.ObjectLiteralExpression
      method = literal ? methodOfProps(ctx, inner?.properties ?? [], method) : ANY_METHOD
    } else if (prop.kind === k.ShorthandPropertyAssignment && prop.name?.text === 'method') {
      method = ANY_METHOD
    } else if (isMethodMember(ctx, prop)) {
      method = ANY_METHOD
    } else if (prop.kind === k.PropertyAssignment) {
      const key = keyName(ctx, prop.name)
      if (key !== null && key !== 'method') continue
      const value = key !== null && prop.initializer ? resolveString(ctx, prop.initializer) : null
      method = value !== null && !value.includes(PLACEHOLDER) ? value.toLowerCase() : ANY_METHOD
    }
  }
  return method
}

function optionsMethod(ctx: ResolveCtx, options: TsNode | undefined): string {
  if (!options) return 'get'
  if (options.kind !== ctx.ts.SyntaxKind.ObjectLiteralExpression) return ANY_METHOD
  return methodOfProps(ctx, options.properties ?? [], 'get')
}

function literalMethod(ctx: ResolveCtx, node: TsNode | undefined): string | null {
  const value = node ? resolveString(ctx, node) : null
  const method = value === null ? '' : value.toLowerCase()
  return VERBS.has(method) ? method : null
}

function locateClientCall(ctx: ResolveCtx, call: TsNode, name: string, receiver: string): Located | null {
  const args = call.arguments ?? []
  if (VERBS.has(name)) return { method: name, pathArg: args[0], kind: 'client' }
  if (name === 'getContract') return { method: 'get', pathArg: args[0], kind: 'client' }
  if (OPTION_METHOD_CALLS.has(name)) return { method: optionsMethod(ctx, args[1]), pathArg: args[0], kind: 'client' }
  if (name !== 'call' && name !== 'callRaw') return null
  const method = literalMethod(ctx, args[0])
  // A method it cannot read keeps its literal path: checked on path only (a client receiver only).
  const pathKnown = method !== null || API_RECEIVER.test(receiver)
  return { method: method ?? ANY_METHOD, pathArg: pathKnown ? args[1] : undefined, kind: 'client' }
}

/** Built-ins whose `get`/`delete` are lookups, never HTTP verbs. */
const NON_HTTP_CTORS = new Set(['Map', 'Set', 'WeakMap', 'WeakSet', 'URLSearchParams', 'FormData', 'Headers'])

/** Is the receiver a same-file `const` bound to `new Map()` and the like? */
function isCollectionReceiver(ctx: ResolveCtx, node: TsNode | undefined): boolean {
  const k = ctx.ts.SyntaxKind
  if (node?.kind !== k.Identifier || ctx.shadowed.has(node.text ?? '')) return false
  const decls = ctx.consts.get(node.text ?? '')
  const init = decls?.length === 1 ? decls[0] : undefined
  const ctor = init?.kind === k.NewExpression ? init.expression : undefined
  return ctor?.kind === k.Identifier && NON_HTTP_CTORS.has(ctor.text ?? '')
}

/** The static member name of a callee: `api.get` and `api['get']` both give `get`. */
function calleeName(ctx: ResolveCtx, callee: TsNode): string | null {
  const k = ctx.ts.SyntaxKind
  if (callee.kind === k.PropertyAccessExpression) return callee.name?.text || null
  if (callee.kind !== k.ElementAccessExpression || !callee.argumentExpression) return null
  const name = resolveString(ctx, callee.argumentExpression)
  return name !== null && !name.includes(PLACEHOLDER) ? name : null
}

/** Is this call an HTTP call, and if so which argument is its path and what is its method? */
function locate(ctx: ResolveCtx, call: TsNode): Located | null {
  const k = ctx.ts.SyntaxKind
  const callee = call.expression
  if (!callee) return null
  const args = call.arguments ?? []
  if (callee.kind === k.Identifier && callee.text && FETCH_NAMES.has(callee.text)) {
    return { method: optionsMethod(ctx, args[1]), pathArg: args[0], kind: 'fetch' }
  }
  const name = calleeName(ctx, callee)
  if (!name) return null
  if (name === 'fetch' && FETCH_HOSTS.has(receiverName(ctx.ts, callee.expression))) {
    return { method: optionsMethod(ctx, args[1]), pathArg: args[0], kind: 'fetch' }
  }
  if (VERBS.has(name) && isCollectionReceiver(ctx, callee.expression)) return null
  return locateClientCall(ctx, call, name, receiverName(ctx.ts, callee.expression))
}

/** Unknown host/base placeholders in front of `/api` (e.g. `${config.url}/api/x`) are dropped. */
const LEADING_HOST_PLACEHOLDER = new RegExp(`^(?:${escapeRe(PLACEHOLDER)})+(?=${escapeRe(API_ROOT)}(?:/|$))`)

type Normalised = { path: string } | { unresolved: true } | null

/** Turn a resolved URL string into an API path, `unresolved`, or `null` (not an API path). */
export function normalisePath(raw: string, kind: CallSite['kind']): Normalised {
  let s = raw.split(/[?#]/)[0]
  s = s.replace(/^(?:https?|wss?):\/\/[^/]*/, '')
  s = s.replace(LEADING_HOST_PLACEHOLDER, '')
  s = s.replace(/\{[^{}/]*\}/g, PLACEHOLDER)
  if (!s.startsWith('/')) return s.includes(PLACEHOLDER) ? { unresolved: true } : null
  const segments = s.split('/').filter((seg) => seg !== '').map((seg) => (/^:\w+$/.test(seg) ? PLACEHOLDER : seg))
  if (segments.some((seg) => seg !== PLACEHOLDER && seg.includes(PLACEHOLDER))) return { unresolved: true }
  const rooted = `/${segments.join('/')}`
  const isApi = rooted === API_ROOT || rooted.startsWith(`${API_ROOT}/`)
  if (kind === 'fetch') return isApi ? { path: rooted } : null
  return { path: isApi ? rooted : `${API_ROOT}${rooted === '/' ? '' : rooted}` }
}

function escapeRe(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\/]/g, '\\$&')
}

interface Scan {
  parsers: Parsers
  sf: TsNode
  ctx: ResolveCtx
  out: Extraction
  file: string
  offset: number
}

function record(scan: Scan, call: TsNode, found: Located): void {
  const { parsers, sf, ctx, out, file } = scan
  const receiver = found.kind === 'fetch' ? '' : receiverName(parsers.ts, call.expression?.expression)
  const line = scan.offset + parsers.ts.getLineAndCharacterOfPosition(sf, call.getStart(sf)).line + 1
  const raw = found.pathArg ? resolveString(ctx, found.pathArg) : null
  const norm = raw === null ? null : normalisePath(raw, found.kind)
  if (norm !== null && 'path' in norm) {
    const argText = found.pathArg ? found.pathArg.getText(sf) : ''
    out.calls.push({ file, line, method: found.method, path: norm.path, receiver, argText, kind: found.kind })
    return
  }
  const unresolved = raw === null || norm !== null
  if (unresolved && (found.kind === 'fetch' || API_RECEIVER.test(receiver))) {
    out.unresolved.push({ file, line, text: call.getText(sf).slice(0, 80) })
  }
}

type Scope = Pick<ResolveCtx, 'consts' | 'shadowed'>

/** A block's own bindings plus those it inherits (a `<script setup>` sees the normal `<script>`'s). */
function blockScope(own: Scope, inherited: Scope | undefined): Scope {
  if (!inherited) return own
  const consts = new Map(inherited.consts)
  for (const [name, decls] of own.consts) consts.set(name, [...(consts.get(name) ?? []), ...decls])
  return { consts, shadowed: new Set([...inherited.shadowed, ...own.shadowed]) }
}

function scanBlock(parsers: Parsers, file: string, block: ScriptBlock, out: Extraction, inherited?: Scope): Scope {
  const { ts } = parsers
  const sf = ts.createSourceFile(file, block.content, ts.ScriptTarget.ESNext, true, ts.ScriptKind.TS)
  const own = collectConsts(ts, sf)
  const scan: Scan = { parsers, sf, ctx: { ts, ...blockScope(own, inherited) }, out, file, offset: block.offset }
  const visit = (node: TsNode): void => {
    if (node.kind === ts.SyntaxKind.CallExpression) {
      const found = locate(scan.ctx, node)
      if (found) record(scan, node, found)
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)
  return own
}

interface ScriptBlock {
  content: string
  offset: number
}

const toBlock = (block: SfcBlock): ScriptBlock => ({ content: block.content, offset: block.loc.start.line - 1 })

/** Extract the HTTP calls of one source file. `file` is relative to the app's `src/`. */
export function extractCalls(parsers: Parsers, file: string, text: string): Extraction {
  const out: Extraction = { calls: [], unresolved: [] }
  if (!file.endsWith('.vue')) {
    scanBlock(parsers, file, { content: text, offset: 0 }, out)
    return out
  }
  const { script, scriptSetup } = parsers.parseSfc(text, { filename: file }).descriptor
  const moduleScope = script ? scanBlock(parsers, file, toBlock(script), out) : undefined
  if (scriptSetup) scanBlock(parsers, file, toBlock(scriptSetup), out, moduleScope)
  return out
}
