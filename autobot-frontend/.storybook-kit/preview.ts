// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { Preview } from '@storybook/vue3';
// The kit's contract and adapter: names only. The values come from one app stylesheet set below.
import '@autobot/ui/tokens';
import '@autobot/ui/adapter';
import '@fontsource/inter/latin-400.css';
import '@fontsource/inter/latin-500.css';
import '@fontsource/inter/latin-600.css';
import '@fontsource/inter/latin-700.css';
// Each app's token values as text, so that only the chosen app's is in the page: both define the
// same names on :root.
import mainTokens from '../src/assets/css/index.css?inline';
import mainBase from '../src/assets/base.css?inline';
import slmStyles from '../../autobot-slm-frontend/src/assets/styles/main.css?inline';
import { sharedParameters } from '../../libs/autobot-ui/storybook/preview.mjs';

const TOKEN_SETS: Record<string, string> = { main: `${mainTokens}\n${mainBase}`, slm: slmStyles };

function applyTokens(app: string): void {
  let sheet = document.getElementById('kit-app-tokens');
  if (!sheet) {
    sheet = document.createElement('style');
    sheet.id = 'kit-app-tokens';
    document.head.appendChild(sheet);
  }
  const css = TOKEN_SETS[app] ?? TOKEN_SETS.main;
  if (sheet.textContent !== css) sheet.textContent = css;
  // The SLM's scheme is keyed on this attribute, as its index.html sets it.
  if (app === 'slm') document.documentElement.dataset.app = 'slm';
  else delete document.documentElement.dataset.app;
}

const preview: Preview = {
  tags: ['autodocs'],
  globalTypes: {
    tokens: {
      description: 'Which application supplies the token values',
      toolbar: {
        title: 'Tokens',
        items: [
          { value: 'main', title: 'Main app' },
          { value: 'slm', title: 'SLM console' },
        ],
        dynamicTitle: true,
      },
    },
    direction: {
      description: 'Text direction',
      toolbar: {
        title: 'Direction',
        items: [
          { value: 'ltr', title: 'Left to right' },
          { value: 'rtl', title: 'Right to left' },
        ],
        dynamicTitle: true,
      },
    },
  },
  initialGlobals: { tokens: 'main', direction: 'ltr' },
  decorators: [
    (story, context) => {
      applyTokens(context.globals.tokens);
      document.documentElement.dir = context.globals.direction;
      return { components: { story }, template: '<story />' };
    },
  ],
  parameters: sharedParameters,
};

export default preview;
