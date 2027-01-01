// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Preview parameters every Storybook shares (#14783). Imports nothing, like base.mjs. `tags` stays
// written out in each preview.ts: Storybook's indexer reads it from the file's source.
export const sharedParameters = {
  actions: { argTypesRegex: '^on[A-Z].*' },
  controls: {
    matchers: {
      color: /(background|color)$/i,
      date: /Date$/i,
    },
  },
}
