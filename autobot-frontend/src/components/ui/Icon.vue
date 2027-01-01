<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  Icon — the main app's import path for the kit's icon component (#24451). It
  draws nothing of its own and is no wrapper: the default export is the kit's
  component itself, so props, attributes, stubs and `findComponent(Icon)` behave
  as before. The path stays because several hundred files import it.

  It reads `@autobot/ui/icon`, not the kit's index: many specs replace
  `@autobot/ui` with a mock that has no `Icon`.
-->
<script lang="ts">
import Icon from '@autobot/ui/icon'

export { ICONS } from '@autobot/ui/icon'
export type { IconName } from '@autobot/ui/icon'
export default Icon
</script>
