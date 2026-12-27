// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * useFocusTrap Composable (#5130)
 *
 * Tab / Shift+Tab focus trap that wraps focus inside a container. Extracted
 * from the byte-for-byte identical handlers in BaseModal.vue and
 * HostSelectionDialog.vue (introduced by #5121 / PR #5016).
 *
 * Only intercepts when focus would leave the container — middle-of-form
 * Tabs fall through to browser default, so devtools / outside clicks stay
 * usable during debugging.
 *
 * Consumer pattern:
 *
 *   const dialogRef = ref<HTMLElement | null>(null)
 *   const { onKeydown } = useFocusTrap(dialogRef)
 *
 *   <template><div ref="dialogRef" @keydown="onKeydown">...</div></template>
 */

import { getCurrentScope, onScopeDispose, type Ref } from 'vue'

/**
 * CSS selector matching natively-focusable elements plus anything with an
 * explicit non-negative tabindex. Kept as a module-level constant so all
 * consumers agree on what "focusable" means — change in one place if
 * `details` / `summary` / contenteditable ever need including.
 *
 * Note: this selector is CSS-only. Use `isTabbable()` to additionally
 * filter out elements that browsers actually skip during Tab navigation
 * (aria-hidden subtrees, [inert] containers, display:none / visibility:
 * hidden ancestors).
 */
export const FOCUSABLE_SELECTOR =
  'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), ' +
  'textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'

/**
 * True if `el` is genuinely tabbable in the current DOM — matches the
 * FOCUSABLE_SELECTOR shape AND respects the runtime visibility / inertness
 * filters that the CSS selector alone can't express.
 *
 * Mirrors the practical "tabbability" detection used by industry libraries
 * (`focus-trap`, `@headlessui/vue`, `@radix-ui/react-focus-scope`):
 *   - Skip descendants of `[aria-hidden="true"]` subtrees
 *   - Skip descendants of `[inert]` containers
 *   - Skip elements with a `display:none` ancestor (walk via
 *     `getComputedStyle` rather than `offsetParent` so jsdom-based unit
 *     tests behave the same as real browsers; jsdom's offsetParent is
 *     unreliable because it doesn't compute layout)
 *   - Skip `visibility:hidden` elements; it is inherited, so the element's own
 *     computed value covers its ancestors
 *
 * Filed as #5373.
 */
export function isTabbable(el: HTMLElement): boolean {
  if (el.closest('[aria-hidden="true"]')) return false
  if (el.closest('[inert]')) return false
  if (getComputedStyle(el).visibility === 'hidden') return false

  // Walk the ancestor chain for display:none. getComputedStyle returns the
  // resolved display value (browsers report defaults like "block"/"inline";
  // jsdom returns "" for unstyled but reports inline `style.display=none`).
  // Either way, a hit on "none" is reliable across both environments.
  let current: HTMLElement | null = el
  while (current) {
    if (getComputedStyle(current).display === 'none') return false
    current = current.parentElement
  }
  return true
}

/** Whether both are radios of one group: Tab reaches such a group once, at its checked radio (#22021). */
function sameRadioGroup(a: Element | null, b: Element | null): boolean {
  return a instanceof HTMLInputElement && b instanceof HTMLInputElement && a.type === 'radio' && b.type === 'radio'
    && a.name !== '' && a.name === b.name && a.form === b.form
}

/** False for a radio that Tab skips, because another one of its group is checked. */
function isTabStop(el: HTMLElement, among: HTMLElement[]): boolean {
  if (!(el instanceof HTMLInputElement) || el.type !== 'radio' || el.checked) return true
  return !among.some((other) => sameRadioGroup(el, other) && (other as HTMLInputElement).checked)
}

/** The elements inside `root` that Tab stops at, in order; a radio group counts once, at its checked radio. */
export function tabStopsIn(root: HTMLElement): HTMLElement[] {
  const all = Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(isTabbable)
  return all.filter((el) => isTabStop(el, all))
}

/**
 * Whether Tab (or Shift+Tab, with `backwards`) would leave the container from `focused`: it is one of the
 * `stops` or a radio of a stop's group, and only radios of that same group lie ahead of it.
 */
function isAtBoundary(focused: Element, stops: HTMLElement[], backwards: boolean): boolean {
  const ownStop = (stop: HTMLElement) => stop === focused || sameRadioGroup(focused, stop)
  const ahead = backwards ? Node.DOCUMENT_POSITION_PRECEDING : Node.DOCUMENT_POSITION_FOLLOWING
  return stops.some(ownStop)
    && !stops.some((stop) => !ownStop(stop) && (focused.compareDocumentPosition(stop) & ahead) !== 0)
}

export interface UseFocusTrapOptions {
  /** `deactivate()` refocuses the element that was focused at `activate()`. Default false. */
  restoreFocus?: boolean
  /** `activate()` focuses the first tabbable element in the container. Default false. */
  initialFocus?: boolean
  /**
   * `activate()` also listens for `keydown` on `document` (removed by
   * `deactivate()`), for callers that cannot bind `onKeydown` on the container.
   * Default false.
   */
  listenOnDocument?: boolean
}

export interface UseFocusTrapReturn {
  /**
   * `keydown` handler to bind on the container. No-op for non-Tab keys and
   * when the container ref is unset — safe to attach unconditionally.
   */
  onKeydown: (event: KeyboardEvent) => void
  /** Records the focused element and focuses the first tabbable, per the options. */
  activate: () => void
  /** Removes the document listener and restores focus, per the options. Idempotent. */
  deactivate: () => void
}

/**
 * Focus trap composable.
 *
 * @param containerRef  Ref to the HTMLElement whose focusable descendants
 *                      should be wrapped. When null, the handler no-ops —
 *                      callers don't need a guard for the "before mounted"
 *                      window.
 * @param options       Opt-in focus restoration, initial focus and a
 *                      document-level listener; all off by default, so a
 *                      caller that only binds `onKeydown` is unchanged.
 */
export function useFocusTrap(
  containerRef: Ref<HTMLElement | null>,
  options: UseFocusTrapOptions = {}
): UseFocusTrapReturn {
  let previousFocus: HTMLElement | null = null
  let active = false

  function tabbables(): HTMLElement[] {
    return containerRef.value ? tabStopsIn(containerRef.value) : []
  }

  function onKeydown(event: KeyboardEvent): void {
    if (event.key !== 'Tab' || !containerRef.value) return
    // With `listenOnDocument`, Tab is heard outside the container too, where it is not ours to handle.
    const focused = document.activeElement
    if (!focused || !containerRef.value.contains(focused)) return

    // CSS-match → tabbability filter. The filter excludes aria-hidden /
    // inert / display:none descendants that the browser would skip
    // during Tab navigation but querySelectorAll returns by structure.
    const focusables = tabbables()
    if (!isAtBoundary(focused, focusables, event.shiftKey)) return // default Tab behavior

    event.preventDefault()
    focusables[event.shiftKey ? focusables.length - 1 : 0].focus()
  }

  function activate(): void {
    if (active) return
    active = true
    previousFocus = document.activeElement as HTMLElement | null
    if (options.listenOnDocument) document.addEventListener('keydown', onKeydown)
    if (options.initialFocus) tabbables()[0]?.focus()
  }

  function deactivate(): void {
    if (!active) return
    active = false
    if (options.listenOnDocument) document.removeEventListener('keydown', onKeydown)
    if (options.restoreFocus && previousFocus) previousFocus.focus()
    previousFocus = null
  }

  if (getCurrentScope()) onScopeDispose(deactivate)

  return { onKeydown, activate, deactivate }
}
