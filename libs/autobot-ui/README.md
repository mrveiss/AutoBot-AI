# @autobot/ui

Shared, **theme-agnostic** UI component kit for AutoBot. One implementation of each
element — consumed by **both** frontends so structure, behavior, and accessibility
stay consistent, while **each app keeps its own color identity**.

- `autobot-frontend` (main user GUI) — its own palette
- `autobot-slm-frontend` (control plane) — its own, distinct palette

This is umbrella [#10860](https://github.com/mrveiss/AutoBot-AI/issues/10860), **Task A**
(scaffold + token contract). Component build-out and per-app migration are Tasks B–D.

## The one rule

**Shared components never hardcode a color, radius, shadow, or font.** They style
exclusively off the semantic tokens in [`src/tokens/contract.css`](./src/tokens/contract.css)
(all prefixed `--aui-`). That indirection is what lets the *same* component wear each
app's identity.

Components also:

- use **scoped CSS** (no dependency on the consuming app's Tailwind build);
- are accessible by default (real semantics, `focus-visible` rings, `aria-*`);
- honor `prefers-reduced-motion` via the token motion values.

`BaseButton.vue` is the canonical reference for all of the above.

## Consuming it (Tasks C/D — not done in Task A)

Each frontend adds a `file:` dependency (mirrors `@autobot/vnc`):

```jsonc
// autobot-frontend/package.json  and  autobot-slm-frontend/package.json
"dependencies": {
  "@autobot/ui": "file:../libs/autobot-ui"
}
```

> Lockfile regeneration for that wiring must run on a machine with npm and lands with
> the first-consume PR (Task C/D), not here — this scaffold PR does not touch either
> app's `package.json`/lockfile, so it cannot break `npm ci`.

Then import the contract once at app startup and use components anywhere:

```ts
import '@autobot/ui/tokens'          // semantic token names + neutral fallbacks
import '@autobot/ui/adapter'         // maps the contract onto the shared semantic names (below)
```

```vue
<script setup lang="ts">
import { BaseButton } from '@autobot/ui'
</script>
<template>
  <BaseButton variant="primary" @click="save">Save</BaseButton>
</template>
```

## Loading states (one convention)

| Where | Use |
|---|---|
| An action in flight (save, run, refresh button) | `<BaseButton :loading="busy">` — a bespoke-styled button not yet on BaseButton may carry `<BaseSpinner size="sm">` until it migrates |
| A content area waiting for data of a known shape | `<BaseSkeleton>` (`shape`, `lines`, `width`, `height`) |
| A content area of unknown shape, or an inline wait | `<BaseSpinner size label>` |
| Existing content refreshing in place | the main app's `LoadingOverlay` (keeps the content visible) |

Never hand-roll a spinner (`animate-spin`, `fa-spin`, a local `@keyframes spin`): the kit
owns the one rotation keyframe. `repo_tests/kit_loading_ratchet_19906_test.py` pins the
count of local `@keyframes spin` and may only go down. Pass a translated `label` to
`BaseSpinner` when nothing visible names the wait; the kit hardcodes no text.

## Icons

One component draws every icon of both apps: `Icon` (`BaseIcon.vue`, #24451), with its drawings in `ICONS`.
Inside the kit import `./BaseIcon.vue`; in an app `import { Icon } from '@autobot/ui'` (the main app keeps
`@/components/ui/Icon.vue`, the same component). Pick the size with `size` (`xs` 12px to `xl` 32px, then `2xl` 48px and `3xl` 64px): its size
classes are not in a cascade layer, so a Tailwind `w-*` or `h-*` class on an `<Icon>` changes nothing. A new
drawing is a new name in `ICONS`, never an `<svg>` in a component
(`repo_tests/inline_svg_icon_ratchet_12729_test.py`).

## Implementing the contract (each app supplies its own values)

The kit ships ONE adapter, [`src/tokens/adapter.css`](./src/tokens/adapter.css), that maps
the `--aui-*` contract onto the shared **semantic names** (`--bg-surface`, `--text-primary`,
`--border-default`, `--color-primary`, `--color-error`, `--radius-md`, ...). It holds no
value. Each app defines those names with its own values, so **same names, different
values → different skins**:

- `autobot-frontend`: `src/assets/css/design-tokens.css` and `themes/`
- `autobot-slm-frontend`: `src/assets/styles/slm-scheme.css` (teal scheme) and `main.css`

An app that leaves one of the adapter's names undefined gets an invalid `--aui-*` token,
so define the name in the app; do not add a fallback to the adapter. (Before this, each
app kept its own copy of the adapter and mapped the contract onto names only it defined.)

Because the kit is Tailwind-v4-independent (scoped CSS + tokens), an app only needs to
provide these values — no Tailwind config wiring for the package is required.

## Brand mark, tooltip, announcer (#18240)

```vue
<script setup lang="ts">
import { BrandMark, BaseTooltip, useAnnounce } from '@autobot/ui'
const { announce } = useAnnounce()
</script>
<template>
  <!-- decorative next to a visible name; pass `label` (translated by the app) to make it a labelled img -->
  <BrandMark :size="32" />
  <BrandMark :label="t('nav.home')" />

  <BaseTooltip :text="t('nav.secrets')" placement="bottom">
    <template #default="{ describedby }">
      <button type="button" :aria-describedby="describedby">...</button>
    </template>
  </BaseTooltip>
</template>
```

- `BrandMark` reads `--aui-brand-bg` / `--aui-brand-fg` (adapter: `--brand-bg` / `--brand-fg`).
  `src/assets/brand/mark.svg` is the standalone copy of the same geometry for favicons.
- `BaseTooltip` reads `--aui-tooltip-delay|hide-delay|offset|max` and `--aui-z-tooltip`
  (adapter: `--tooltip-*`, `--z-tooltip`). The kit holds no strings; pass `text` or the `content` slot.
- `useAnnounce()` is the single screen-reader announcer (body-level `aria-live` region).

## Choosing between options

| The user | Use |
|---|---|
| picks one of 2 to 5 options that are all in view (a layout, a depth, a mode) | `BaseSegmented` |
| switches between panels of content | `BaseTabs` |
| turns one option on or off by itself | `BaseChip` |
| applies a setting at once, on or off | `BaseSwitch` |
| picks one of more options than fit in a row | `BaseSelectMenu` |

`BaseSegmented` (#22021) was chosen over a documented group of pressed `BaseButton`s: it is made of native radio
inputs, so exclusive choice, arrow keys and "2 of 3" come from the browser and no screen writes them again. The
chosen segment looks as the mockups draw it (`.seg.on`): a surface fill, a border and heavier text. Always name the
group, with `aria-label` or with `aria-labelledby` where its label is on screen.

## Density

Density is a token scope, never a prop. `src/tokens/density.css` is the one home of the numbers;
the adapter imports it, so both apps load the same file and neither restates a size. Comfortable is
the `:root` default, and `[data-layout-density="compact"|"spacious"]` on `<html>` or on a region
changes the spacing unit and the table metrics. Everything else (`--spacing-xs` to `--spacing-2xl`,
page edges, card padding) is a multiple of the unit. An app sets only how many units it wants:
`--card-padding-steps`, `--content-padding-x-steps`, `--content-padding-y-steps`.
Primitives consume the result (`--aui-density-unit`, `--aui-card-padding`, `--aui-table-row-h`,
`--aui-table-cell-py`, mapped in `src/tokens/adapter.css`) and never learn density exists.
Do not add `.density-*` classes: that would define density twice.

## Part names

Every internal region of a composite primitive carries a stable `data-slot="<part>"`
attribute, and the primitive's stylesheet targets it (`[data-slot="card-body"] { ... }`).

- Format: lowercase kebab-case, prefixed by the primitive (`card-header`, `table-cell`).
- **A part name is public API.** Renaming or removing one is a breaking change; the names are
  pinned by `src/components/__tests__/Parts.test.ts`.
- A view that must restyle a region targets its `data-slot`, never a class of its own reached
  into the DOM shape.
- Add part names only to primitives merged into the kit. Do not retrofit them onto unmerged forks.

| Primitive | Parts |
|---|---|
| `BaseCard` | `card`, `card-header`, `card-heading`, `card-title`, `card-subtitle`, `card-actions`, `card-body`, `card-footer` |
| `BaseTable` | `table`, `table-controls`, `table-tools`, `table-sr`, `table-scroll`, `table-grid`, `table-caption`, `table-head-cell`, `table-check`, `table-checkbox`, `table-sort`, `table-arrow`, `table-row`, `table-toggle`, `table-detail`, `table-cell`, `table-state`, `table-footer` |
| `PageHeader` | `page-header`, `page-header-breadcrumb`, `page-header-row`, `page-header-start`, `page-header-text`, `page-header-eyebrow`, `page-header-title`, `page-header-title-text`, `page-header-subtitle`, `page-header-actions`, `page-header-toolbar` |
| `BaseInput` | `input`, `input-label`, `input-asterisk`, `input-control`, `input-affix`, `input-field`, `input-clear`, `input-error`, `input-helper` |
| `BaseTextarea` | `textarea` |
| `BaseCheckbox` | `checkbox`, `checkbox-box`, `checkbox-input`, `checkbox-mark`, `checkbox-label` |
| `BaseSegmented` | `segmented`, `segmented-item`, `segmented-input`, `segmented-label` |
| `EmptyState` | `empty`, `empty-icon`, `empty-title`, `empty-description`, `empty-actions` |
| `BaseButton` | `button`, `button-label`, `button-spinner` |
| `BaseBadge` | `badge`, `badge-remove` |

Class names (`aui-*`) stay on the elements as a compatibility alias and for state modifiers (`aui-table__row--selected`, `aui-btn--primary`, ...). The kit stylesheet targets `data-slot`; modifiers remain classes because they are state, not parts.

`EmptyState` draws its title as a `<p>`. Pass `heading-level` (2-6) where the title is a heading of the page.

## Token contract

See [`src/tokens/contract.css`](./src/tokens/contract.css) for the authoritative list.
Groups: brand/interactive color, neutrals/chrome, status colors, focus, radius,
elevation, typography, spacing, motion. The values there are **neutral fallbacks** so
the kit renders unthemed in isolation (Storybook/tests) — apps override them.

## Build

```bash
npm run build   # Vite library build → ES + CJS (vue kept external)
```
