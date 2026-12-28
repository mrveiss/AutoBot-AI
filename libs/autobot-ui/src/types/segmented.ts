// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0

/** One choice of BaseSegmented (#22021). The label is translated by the app. */
export interface SegmentedOption<T extends string = string> {
  value: T
  label: string
  disabled?: boolean
}
