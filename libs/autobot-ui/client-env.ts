// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Server addresses never reach the web client (#16258).
 *
 * Vite replaces a whole-object read of `import.meta.env` with every `VITE_*` variable of the build,
 * read by the source or not, so removing a read does not remove the value. A build passes the result
 * of `addressDefines` to `define`, which blanks every variable NAMED like an address. The rule is on
 * the name, so a new variable named with one of the words below is blanked without anyone listing it;
 * one named with another word is not. Variables named like a password, secret, token, credential or
 * API key are blanked too, whatever their value. A bare `KEY` is not one: it names key bindings.
 */
const ADDRESS_NAME =
  /(^|_)(HOSTS?|HOSTNAMES?|IPS?|IPV[46]|URLS?|URIS?|ORIGINS?|ADDR|ADDRESS|ADDRESSES|ENDPOINTS?|DOMAINS?|TARGETS?)(_|$)/

const SECRET_NAME =
  /(^|_)(PASSWORDS?|PASSWD|SECRETS?|TOKENS?|CREDENTIALS?|(API|ACCESS|AUTH|PRIVATE|SERVICE|SIGNING|ENCRYPTION)_?KEYS?)(_|$)/

/** A path setting, blanked only when it was given as an absolute URL. */
const PATH_THAT_MAY_BE_A_URL = 'VITE_API_BASE_PATH'

const isAbsoluteUrl = (value: string): boolean => value.startsWith('//') || value.includes('://')

/** What the user app keeps: only what an operator sets on purpose (the API address, the browser panel's start page). */
export const USER_APP_KEPT_ADDRESSES = ['VITE_API_BASE_URL', 'VITE_API_URL', 'VITE_BROWSER_DEFAULT_URL'] as const

/** A same-origin path such as `/slm` names no server. */
const isRelativePath = (value: string): boolean => value.startsWith('/') && !value.startsWith('//')

/**
 * `define` entries that blank the address and secret variables in *env*.
 *
 * @param env every variable of the build, as `loadEnv(mode, dir, '')` returns it
 * @param keep the names this bundle needs; each one ships with its value
 */
export function addressDefines(
  env: Readonly<Record<string, string | undefined>>,
  keep: readonly string[],
): Record<string, string> {
  const namesAServer = (name: string, value: string): boolean =>
    name === PATH_THAT_MAY_BE_A_URL ? isAbsoluteUrl(value) : ADDRESS_NAME.test(name) && !isRelativePath(value)
  const mustNotShip = (name: string, value: string): boolean => SECRET_NAME.test(name) || namesAServer(name, value)
  const blanked = Object.entries(env).filter(
    ([name, value]) => name.startsWith('VITE_') && !keep.includes(name) && mustNotShip(name, value ?? ''),
  )
  return Object.fromEntries(blanked.map(([name]) => [`import.meta.env.${name}`, '""']))
}
