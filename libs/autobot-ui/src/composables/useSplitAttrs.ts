// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Splits a wrapped form control's fallthrough attributes (BaseInput, BaseCheckbox): `class`,
// `style` and `data-*` land on the wrapper, everything else (id, name, aria-*, listeners) on
// the native control. The component sets `inheritAttrs: false`.
//
// Plain functions, not computed: attrs is not reactive, the render re-reads it on every update.

import { useAttrs } from 'vue'

const WRAPPER_ATTR = /^(class|style|data-.+)$/

export function useSplitAttrs() {
  const attrs = useAttrs()
  const pick = (onWrapper: boolean): Record<string, unknown> =>
    Object.fromEntries(Object.entries(attrs).filter(([key]) => WRAPPER_ATTR.test(key) === onWrapper))

  return { attrs, wrapperAttrs: () => pick(true), controlAttrs: () => pick(false) }
}
