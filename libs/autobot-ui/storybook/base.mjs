// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The one Storybook base configuration (#14783): both apps' main.js and the kit's spread it and
// add only their own story paths. It imports nothing, because the kit directory has no Storybook
// installed: each addon and framework name is resolved from the app that runs the build.

/** Relative to a config directory one level below an app's root. */
export const KIT_STORIES = '../../libs/autobot-ui/src/**/*.stories.ts'

export const sharedMain = {
  // Storybook reports usage to its vendor and asks it for news unless told not to; external telemetry is off
  // everywhere. One report goes out before this file is read: the package scripts pass --disable-telemetry for it.
  core: { disableTelemetry: true, disableWhatsNewNotifications: true },
  addons: ['@storybook/addon-docs'],
  framework: {
    name: '@storybook/vue3-vite',
    options: {},
  },
  docs: {
    autodocs: 'tag',
  },
}
