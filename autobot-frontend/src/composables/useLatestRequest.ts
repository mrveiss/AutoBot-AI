// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Re-export shim: the implementation lives in `@autobot/ui`, so both apps use one copy (#14778).
 * Kept so this app's importers and test mocks of this path keep resolving, like the `usePollingJob` shim.
 */
export { useLatestRequest } from '@autobot/ui'
