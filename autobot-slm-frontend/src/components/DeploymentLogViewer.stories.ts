// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// A dialog #14777 moved onto the kit BaseModal (#14783). No backend runs in Storybook, so a request it makes fails.
import type { Meta, StoryObj } from '@storybook/vue3'
import DeploymentLogViewer from './DeploymentLogViewer.vue'

const meta = {
  title: 'Deployments/DeploymentLogViewer',
  component: DeploymentLogViewer,
  args: { deploymentId: 'deployment-1', visible: true },
} satisfies Meta<typeof DeploymentLogViewer>

export default meta
type Story = StoryObj<typeof meta>

export const Open: Story = {}
