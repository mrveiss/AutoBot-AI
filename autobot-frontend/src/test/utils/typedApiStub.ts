// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * An API stand-in whose typed `call` and `callRaw` answer from the plain verbs of a test, with the address filled in.
 * A test then names addresses and sets answers per verb, whichever form the code under test uses. A verb that the
 * test does not give fails the call, as a missing method would.
 */
import { fillPathParams } from '@autobot/ui'

type Verb = (...args: never[]) => unknown
type Verbs = Partial<Record<'get' | 'post' | 'put' | 'delete' | 'rawRequest', Verb>>
interface TypedInit { path?: Record<string, unknown>; body?: unknown }

const verbOf = (verbs: Verbs, name: keyof Verbs) => {
  const verb = verbs[name]
  if (!verb) throw new Error(`the test gives no answer for ${name}`)
  return verb as (...args: unknown[]) => unknown
}

export function typedApiStub<V extends Verbs>(verbs: V) {
  return {
    ...verbs,
    call: async (method: 'get' | 'post' | 'put' | 'delete', template: string, init: TypedInit = {}): Promise<unknown> => {
      const { path, body, ...options } = init
      const url = fillPathParams(template, path)
      const verb = verbOf(verbs, method)
      return body === undefined ? verb(url) : verb(url, body, options)
    },
    callRaw: async (method: string, template: string, init: TypedInit = {}): Promise<unknown> =>
      verbOf(verbs, 'rawRequest')(fillPathParams(template, init.path), { method: method.toUpperCase() }),
  }
}
