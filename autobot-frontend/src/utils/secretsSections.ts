// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Sections other packages add to the Secrets page (#21909). `/secrets` is the one place secrets are managed, but the
 * page does not know who builds on it: a package registers its section from its own directory, and the page shows a
 * tab for it and opens it at `/secrets?view=<id>`.
 *
 * For this page only, on purpose. The menu-page connection point of #23844 replaces it.
 */
import type { Component } from 'vue'
import type { LocationQuery } from 'vue-router'

/** The page's own section; a package cannot take its id. */
export const DUPLICATES_VIEW = 'duplicates'

export interface SecretsSection {
  /** The value of `?view=` that opens it. */
  id: string
  /** i18n key of the tab. */
  labelKey: string
  /** Pass a lazy one (`defineAsyncComponent`), so the page does not load it for people who never open it. */
  component: Component
  /** The component's props for the address it is opened at; other props mean a new instance. */
  props: (query: LocationQuery) => Record<string, unknown>
  /** What the tab's link adds to `?view=<id>`, or null while there is nothing to offer a tab for. */
  tabQuery: () => Record<string, string> | null
}

const sections = new Map<string, SecretsSection>()

/** Add a section. A second one with the same id is a programming error, never a replacement. */
export function addSecretsSection(section: SecretsSection): void {
  if (section.id === DUPLICATES_VIEW || sections.has(section.id)) {
    throw new Error(`The Secrets page already has a section "${section.id}"`)
  }
  sections.set(section.id, section)
}

export function secretsSections(): SecretsSection[] {
  return [...sections.values()]
}
