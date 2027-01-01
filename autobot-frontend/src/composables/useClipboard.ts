// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Re-export shim -- the implementation lives in `@autobot/ui` (#17815), where the SLM console uses it too.
 * Re-exported rather than migrating every call site, as `useToast` does in the SLM (#14907).
 */
export {
  useClipboard,
  useClipboardWithMessage,
  useClipboardElement,
  type ClipboardOptions,
  type UseClipboardReturn,
} from '@autobot/ui'
