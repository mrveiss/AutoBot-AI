// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// The one home of `?redirect=`: who may be named in it, and how it is written.
//
// Two readers, two rules.
//   - The login page and the router guard (#14080) use `safeReturnTarget`: any
//     page of this app, so that a person whose session ended comes back to it.
//   - The company selector (GH#13996) uses `safeRedirectTarget`, which keeps the
//     short prefix list. It follows the value when a company is picked, and its
//     two producers (`llcCompanyParamGuard`, `AutomationCompanyRedirectView`)
//     only name company pages, so a crafted link cannot turn that click into a
//     jump to another part of the app.
//
// The producers (`loginRoute`, `loginUrl`) leave out what must not travel in an
// address. This module imports no router: ApiClient uses it, and the router
// imports the stores that use ApiClient.

import type { RouteLocationNormalizedLoaded, RouteLocationRaw, Router } from 'vue-router'
import { PROVIDER_OAUTH_CALLBACK_PATH } from '@/utils/providerOAuth'

/**
 * Route prefixes the company selector's destination may point at. A destination
 * is accepted when it is the prefix itself or a path below it — never a bare
 * string match, so `/automation-evil` is rejected while `/automation/canvas`
 * is not.
 */
const COMPANY_PREFIXES = ['/llc', '/automation'] as const

/**
 * Pages nobody is returned to after signing in: the login page (a loop), the
 * provider sign-in callback (its query is a one-time code), and shared
 * conversations (the token in the path is the key to the conversation).
 */
const NEVER_RETURN_TO = ['/login', PROVIDER_OAUTH_CALLBACK_PATH, '/shared'] as const

/** Query or hash parameter names whose value is a secret. */
const SECRET_NAME = /(token|secret|password|passwd|api_?key|ticket|signature)$|^(code|state|key|sig|auth|jwt|otp|pwd)$/i

/** An encoded dot, slash, backslash or control character, however often it was encoded. */
const ENCODED_PATH_TRICK = /%(25)*(2e|2f|5c|7f|[01][0-9a-f])/i

const CATCH_ALL_PATH = '/:pathMatch(.*)*'

/**
 * Longest address carried whole. Encoded into `?redirect=` it can triple, and a web server refuses a request line
 * of a few thousand characters, which would lose the login page itself.
 */
export const MAX_RETURN_ADDRESS_LENGTH = 1500

const pathOf = (address: string): string => address.split(/[?#]/)[0]

const isUnder = (path: string, prefix: string): boolean => path === prefix || path.startsWith(`${prefix}/`)

/**
 * `raw` when it is a plain path of this origin, else `null`: no scheme, no
 * `//host`, no backslash, no control character, no dot segment and no encoded
 * spelling of one.
 */
function plainAppPath(raw: unknown): string | null {
  if (typeof raw !== 'string') return null
  // Absolute URLs (`https://host/…`) and anything with a scheme fail here.
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/\\')) return null
  // Browsers strip control characters from URLs, which can re-form `/<TAB>/host`
  // into a scheme-relative one.
  if (hasControlCharacter(raw)) return null

  const path = pathOf(raw)
  if (path.includes('\\') || ENCODED_PATH_TRICK.test(path)) return null
  // `history.pushState` collapses dot segments, so `/automation/../../x` would
  // pass a prefix check and still land somewhere else.
  return path.split('/').some((segment) => segment === '.' || segment === '..') ? null : raw
}

/** True when `value` contains a C0 control character or DEL. (Char codes: a control-character regex is a lint error.) */
function hasControlCharacter(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i)
    if (code < 0x20 || code === 0x7f) return true
  }
  return false
}

function carriesSecret(address: string): boolean {
  const [beforeHash, ...hash] = address.split('#')
  const query = beforeHash.slice(pathOf(beforeHash).length + 1)
  return [query, hash.join('#')].some((part) =>
    [...new URLSearchParams(part).keys()].some((name) => SECRET_NAME.test(name)),
  )
}

/**
 * What of `address` may be kept as a place to return to: nothing for the pages above or for `/` (it only leads on,
 * and signing in has its own first page), the bare path when the query or hash names a secret or the whole is too
 * long, else all of it.
 */
export function returnAddress(address: string): string | null {
  const path = pathOf(address)
  const normalised = path.replace(/\/+$/, '').toLowerCase() // vue-router matches case-insensitively; '/' becomes ''
  if (!normalised || NEVER_RETURN_TO.some((prefix) => isUnder(normalised, prefix))) return null
  if (!carriesSecret(address) && address.length <= MAX_RETURN_ADDRESS_LENGTH) return address
  return path.length <= MAX_RETURN_ADDRESS_LENGTH ? path : null
}

/** The login route, remembering the page of `route`. A visit that `/` led there names no page. */
export function loginRoute(route: Pick<RouteLocationNormalizedLoaded, 'fullPath' | 'redirectedFrom'>): RouteLocationRaw {
  const redirect = route.redirectedFrom?.path === '/' ? null : returnAddress(route.fullPath)
  return redirect ? { name: 'login', query: { redirect } } : { name: 'login' }
}

/** The login page address for a full page load, remembering the page at `location`. */
export function loginUrl(location: Pick<Location, 'pathname' | 'search' | 'hash'>): string {
  const redirect = returnAddress(`${location.pathname}${location.search ?? ''}${location.hash ?? ''}`)
  return redirect ? `/login?redirect=${encodeURIComponent(redirect)}` : '/login'
}

/**
 * Validate a `?redirect=` value read after signing in.
 *
 * @returns a page `router` knows, or `null`. Whether the person may see it is
 * for the router's own guard to decide when they get there.
 */
export function safeReturnTarget(raw: unknown, router: Router): string | null {
  const plain = plainAppPath(raw)
  const target = plain === null ? null : returnAddress(plain)
  if (target === null) return null
  const { matched } = router.resolve(target)
  const page = matched[matched.length - 1]
  return page && page.path !== CATCH_ALL_PATH ? target : null
}

/**
 * Validate the company selector's `?redirect=` destination.
 *
 * @param raw the raw query value (`route.query.redirect`)
 * @returns the destination when it is safe to navigate to, else `null`
 */
export function safeRedirectTarget(raw: unknown): string | null {
  const target = plainAppPath(raw)
  if (target === null) return null
  return COMPANY_PREFIXES.some((prefix) => isUnder(pathOf(target), prefix)) ? target : null
}
