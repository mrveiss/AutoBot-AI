// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The shared kit's own Storybook (libs/autobot-ui, #14783): kit stories only, viewed under either
// app's token values. It lives here because Storybook is installed here and the kit has no
// installation of its own. Run with `npm run storybook:kit`; the build also needs
// autobot-slm-frontend installed, for the SLM stylesheet preview.ts loads.
import { KIT_STORIES, sharedMain } from '../../libs/autobot-ui/storybook/base.mjs';

/** @type { import('@storybook/vue3-vite').StorybookConfig } */
const config = { ...sharedMain, stories: [KIT_STORIES] };
export default config;
