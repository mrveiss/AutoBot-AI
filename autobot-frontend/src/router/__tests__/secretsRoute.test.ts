// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #21909: a link to one part of the credentials reaches the list as its props.
import { expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

vi.mock('@/plugins/api', () => ({ useApiClient: () => ({ get: vi.fn().mockResolvedValue([]) }) }))

import { routes } from '@/router'
import { secretsDeepLink } from '@/utils/secretsDeepLink'

it('hands the query of /secrets to the list', () => {
  const router = createRouter({ history: createMemoryHistory(), routes })
  const to = router.resolve('/secrets?vault=general&type=infrastructure_host')
  const props = to.matched.at(-1)?.props.default as (route: typeof to) => unknown
  expect(props(to)).toEqual(secretsDeepLink(to.query))
  expect(props(to)).not.toEqual(secretsDeepLink({}))
})
