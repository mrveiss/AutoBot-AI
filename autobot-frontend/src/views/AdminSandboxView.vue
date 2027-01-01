<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!--
  AdminSandboxView — code-execution sandbox file inspector.
  Wires useFileSandbox() into a UI panel (GH#7773 wire-in requirement).
  Lists the task workspaces with their limits and removes one on confirmation (#20976).
-->
<template>
  <div class="admin-sandbox-view view-container">
    <div class="page-header">
      <div class="page-header-content">
        <h2 class="page-title">{{ t('admin.sandbox.title') }}</h2>
        <p class="page-subtitle">{{ t('admin.sandbox.subtitle') }}</p>
      </div>
    </div>

    <SandboxFileBrowser />

    <TaskWorkspacesPanel />
  </div>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import TaskWorkspacesPanel from '@/components/admin/TaskWorkspacesPanel.vue'
import SandboxFileBrowser from '@/components/file-browser/SandboxFileBrowser.vue'

const { t } = useI18n()
</script>

<style scoped>
.admin-sandbox-view {
  padding: 1.5rem;
}
</style>
