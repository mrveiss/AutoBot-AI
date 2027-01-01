// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

// The shared base (#14783); only the story paths are this app's. The port (6007) and VITE_API_URL
// are set by this app's `storybook` scripts.
import { KIT_STORIES, sharedMain } from '../../libs/autobot-ui/storybook/base.mjs'

/** @type { import('@storybook/vue3-vite').StorybookConfig } */
const config = { ...sharedMain, stories: ['../src/**/*.stories.ts', KIT_STORIES] }
export default config
