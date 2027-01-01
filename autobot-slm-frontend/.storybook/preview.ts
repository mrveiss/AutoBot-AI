// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { setup, type Preview } from '@storybook/vue3'
import { createPinia } from 'pinia'
import { createRouter, createMemoryHistory } from 'vue-router'
// The stylesheets src/main.ts loads, in its order. index.html marks the page as the SLM, which
// selects this app's colours; a story has its own page (#14778).
import '../src/assets/styles/main.css'
import '@autobot/ui/tokens'
import '@autobot/ui/adapter'
// The app's own i18n instance: components that call `$t`/`useI18n` cannot render without it.
import i18n from '../src/i18n'
import { sharedParameters } from '../../libs/autobot-ui/storybook/preview.mjs'

document.documentElement.dataset.app = 'slm'

const pinia = createPinia()
const router = createRouter({ history: createMemoryHistory(), routes: [] })

// Stories mount components that call useXStore()/useRouter(); give every story
// app the same Pinia and router, which were created here but never installed.
setup((app) => {
  app.use(pinia)
  app.use(router)
  app.use(i18n)
})

const preview: Preview = {
  // English, whatever the browser's locale, as in the main app's Storybook.
  loaders: [
    async () => {
      ;(i18n.global as unknown as { locale: string }).locale = 'en'
      return {}
    },
  ],
  parameters: sharedParameters,
}

export default preview
