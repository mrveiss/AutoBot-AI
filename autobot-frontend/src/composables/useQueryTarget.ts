// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Open what a `?key=<id>` link names, once (#14007).
 *
 * The same watch on the route query the knowledge browser uses for `?doc=`, plus: the key is taken out of
 * the address before the target opens. So a refresh or going back does not open it again, and the same
 * link works a second time.
 */
import { watch, type Ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

/**
 * *read* says which id the query gives under *key* (see `workflowDeepLink`). *ready* holds the link until
 * what it opens from has loaded. Call during component setup.
 */
export function useQueryTarget(
  key: string,
  read: (query: Record<string, unknown> | undefined) => string | null,
  open: (id: string) => unknown,
  ready?: Ref<boolean>,
): void {
  const route = useRoute()
  const router = useRouter()
  watch(
    () => (ready && !ready.value ? null : read(route?.query)),
    async (id) => {
      if (!id) return
      const query = { ...route.query }
      delete query[key]
      await router.replace({ query, hash: route.hash })
      await open(id)
    },
    { immediate: true },
  )
}
