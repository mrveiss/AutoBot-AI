// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// BaseModal behavioral tests (#14786 batch 1) — the highest-risk of the 5
// exported components (70 consumer call sites across both apps). Covers
// BaseModal's OWN contract: props driving classes/attrs, slots rendering,
// v-model + close events firing on the right triggers. It does NOT assert on
// the internals of useFocusTrap / useFocusRestore / useInitialFocus /
// useBodyScrollLock — those composables are out of scope for this batch
// (covered directly in batch 2); they still run as part of mounting
// BaseModal (it calls them unconditionally in <script setup>), and nothing
// they touch (document.activeElement, document.body.style, getComputedStyle,
// querySelectorAll, .focus()) is unavailable under jsdom.
//
// Teleport is stubbed (renders its default slot content in place instead of
// moving it to document.body) — the pattern first proven in the
// main app's (now removed) copy of this suite, whose focus-trap cases (#5016)
// live at the bottom of this file. That keeps the
// teleported dialog content directly queryable via wrapper.find() instead of
// requiring raw `document.body.querySelector` calls. `attachTo: document.body`
// is still required so focus-related DOM state stays live (document.activeElement
// only updates for elements attached to a real document).
//
// modelValue starts `true` on every mount here (not toggled false→true), so the
// dialog is in the DOM right after mount. BaseModal's <Transition> has `appear`
// (#14777), so an enter transition still runs on that first render: its
// after-enter hook, which moves initial focus in, fires a few animation frames
// later. Focus tests wait for it with settleInitialFocus() (#22026). All the
// close-trigger tests just assert the emit, which `handleClose` fires
// synchronously regardless of any transition/animation state.

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import BaseModal, { type ModalSize } from '../BaseModal.vue'

const SIZES: ModalSize[] = ['sm', 'md', 'lg']

const DEFAULT_SLOTS = { default: '<button class="body-btn">Body</button>' }

function mountModal(props: Record<string, unknown> = {}, slots: Record<string, string> = DEFAULT_SLOTS) {
  return mount(BaseModal, {
    props: { modelValue: true, title: 'Dialog title', ...props },
    slots,
    global: { stubs: { Teleport: true, Transition: false } },
    attachTo: document.body,
  })
}

// BaseModal moves focus in from <Transition appear @after-enter> (useInitialFocus), which fires after
// the transition's frame callbacks, not on mount(). A test that moves focus first and then awaits
// races that step under load (#22026): the late focusFirst() steals focus back to the close button.
// Wait for the component's own step to land before the test touches focus.
async function settleInitialFocus(wrapper: ReturnType<typeof mountModal>) {
  await flushPromises()
  const dialog = wrapper.find('[role="dialog"]').element
  await vi.waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true))
}

describe('BaseModal', () => {
  beforeEach(() => {
    document.body.replaceChildren()
  })

  describe('modelValue gating', () => {
    it('does not render the dialog when modelValue=false', async () => {
      // fails if `v-if="modelValue"` is removed or inverted
      const wrapper = mountModal({ modelValue: false })
      await flushPromises()
      expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
      wrapper.unmount()
    })

    it('renders role="dialog" and aria-modal="true" when modelValue=true', async () => {
      // fails if the static a11y attrs on the dialog element are changed or removed
      const wrapper = mountModal()
      await flushPromises()
      const dialog = wrapper.find('[role="dialog"]')
      expect(dialog.exists()).toBe(true)
      expect(dialog.attributes('aria-modal')).toBe('true')
      wrapper.unmount()
    })
  })

  describe('sheet', () => {
    it('adds the bottom-sheet overlay modifier only when sheet is set', () => {
      expect(mountModal().find('.aui-dialog-overlay-sheet').exists()).toBe(false)
      expect(mountModal({ sheet: true }).find('.aui-dialog-overlay-sheet').exists()).toBe(true)
    })
  })

  describe('role', () => {
    it('is a dialog by default', async () => {
      // fails if the default of the `role` prop changes
      const wrapper = mountModal()
      await flushPromises()
      expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
      expect(wrapper.find('[role="alertdialog"]').exists()).toBe(false)
      wrapper.unmount()
    })

    it('renders an alertdialog when asked, labelled and modal as before', async () => {
      // fails if `role` is not bound on the dialog element (the old literal ignored it)
      const wrapper = mountModal({ role: 'alertdialog' })
      await flushPromises()
      const dialog = wrapper.find('[role="alertdialog"]')
      expect(dialog.exists()).toBe(true)
      expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
      expect(dialog.attributes('aria-modal')).toBe('true')
      expect(wrapper.find('h3').attributes('id')).toBe(dialog.attributes('aria-labelledby'))
      wrapper.unmount()
    })
  })

  describe('aria labelling', () => {
    it('wires aria-labelledby/aria-describedby to the actual header/content element ids', async () => {
      // fails if titleId/descriptionId stop being applied to the h3 / content
      // div they claim to label — the attribute could still be "present" and
      // non-empty while pointing at nothing, which is the real a11y break
      const wrapper = mountModal()
      await flushPromises()
      const dialog = wrapper.find('[role="dialog"]')
      const labelledby = dialog.attributes('aria-labelledby')
      const describedby = dialog.attributes('aria-describedby')
      expect(labelledby).toBeTruthy()
      expect(describedby).toBeTruthy()
      expect(wrapper.find('h3').attributes('id')).toBe(labelledby)
      expect(wrapper.find('.aui-dialog-content').attributes('id')).toBe(describedby)
      wrapper.unmount()
    })
  })

  describe('title prop vs #title slot', () => {
    it('renders the title prop in the header when no #title slot is given', async () => {
      // fails if `<slot name="title">{{ title }}</slot>` stops falling back to the prop
      const wrapper = mountModal({ title: 'My Dialog' })
      await flushPromises()
      expect(wrapper.find('h3').text()).toBe('My Dialog')
      wrapper.unmount()
    })

    it('lets the #title slot override the title prop', async () => {
      // fails if the slot fallback is replaced with unconditional prop
      // rendering (the slot would stop taking priority over the prop)
      const wrapper = mountModal({ title: 'Prop title' }, { ...DEFAULT_SLOTS, title: '<em>Slot title</em>' })
      await flushPromises()
      const h3 = wrapper.find('h3')
      expect(h3.text()).toBe('Slot title')
      expect(h3.text()).not.toContain('Prop title')
      wrapper.unmount()
    })
  })

  describe('default and #actions slots', () => {
    it('renders the default slot inside .aui-dialog-content', async () => {
      // fails if the unnamed <slot></slot> is removed from .aui-dialog-content
      const wrapper = mountModal()
      await flushPromises()
      expect(wrapper.find('.aui-dialog-content .body-btn').exists()).toBe(true)
      wrapper.unmount()
    })

    it('omits .aui-dialog-actions when no #actions slot is provided', async () => {
      // fails if `v-if="$slots.actions"` is dropped (an empty footer would
      // always render, wasting layout space for every consumer that has no actions)
      const wrapper = mountModal()
      await flushPromises()
      expect(wrapper.find('.aui-dialog-actions').exists()).toBe(false)
      wrapper.unmount()
    })

    it('renders .aui-dialog-actions with the #actions slot content when provided', async () => {
      // fails if the #actions slot stops being projected into .aui-dialog-actions
      const wrapper = mountModal({}, { ...DEFAULT_SLOTS, actions: '<button class="confirm">OK</button>' })
      await flushPromises()
      const actions = wrapper.find('.aui-dialog-actions')
      expect(actions.exists()).toBe(true)
      expect(actions.find('.confirm').exists()).toBe(true)
      wrapper.unmount()
    })
  })

  describe('showClose / closeLabel', () => {
    it('renders a close button with aria-label="Close" by default', async () => {
      // fails if showClose's withDefaults() default changes from true, or
      // closeLabel's default changes from 'Close'
      const wrapper = mountModal()
      await flushPromises()
      expect(wrapper.find('.aui-dialog-close').attributes('aria-label')).toBe('Close')
      wrapper.unmount()
    })

    it('omits the close button when showClose=false', async () => {
      // fails if `v-if="showClose"` is dropped from the close button
      const wrapper = mountModal({ showClose: false })
      await flushPromises()
      expect(wrapper.find('.aui-dialog-close').exists()).toBe(false)
      wrapper.unmount()
    })

    it('uses the closeLabel prop as the close button aria-label', async () => {
      // fails if `:aria-label="closeLabel"` stops reading the prop
      const wrapper = mountModal({ closeLabel: 'Dismiss dialog' })
      await flushPromises()
      expect(wrapper.find('.aui-dialog-close').attributes('aria-label')).toBe('Dismiss dialog')
      wrapper.unmount()
    })
  })

  describe('size / width', () => {
    it.each(SIZES)('applies the aui-dialog-%s class for size=%s', async (size) => {
      // fails if a ModalSize value stops mapping to its own aui-dialog-{size} class
      const wrapper = mountModal({ size })
      await flushPromises()
      expect(wrapper.find('.aui-dialog').classes()).toContain(`aui-dialog-${size}`)
      wrapper.unmount()
    })

    it('defaults to size=md when no size prop is given', async () => {
      // fails if the `size` prop's withDefaults() default changes from 'md'
      const wrapper = mountModal()
      await flushPromises()
      expect(wrapper.find('.aui-dialog').classes()).toContain('aui-dialog-md')
      wrapper.unmount()
    })

    it('applies a numeric width as an inline pixel max-width, overriding size', async () => {
      // fails if numeric widths stop being suffixed with "px", or dialogStyle
      // stops overriding the size-derived max-width via inline style
      const wrapper = mountModal({ size: 'sm', width: 640 })
      await flushPromises()
      const dialog = wrapper.find('.aui-dialog')
      expect(dialog.classes()).toContain('aui-dialog-sm')
      expect(dialog.attributes('style') || '').toContain('max-width: 640px')
      wrapper.unmount()
    })

    it('passes a string width through unchanged', async () => {
      // fails if string widths are coerced/suffixed instead of passed through as-is
      const wrapper = mountModal({ width: '42rem' })
      await flushPromises()
      expect(wrapper.find('.aui-dialog').attributes('style') || '').toContain('max-width: 42rem')
      wrapper.unmount()
    })

    it('adds no inline max-width when width is absent (size preset governs)', async () => {
      // fails if dialogStyle stops returning undefined for an absent width,
      // e.g. always emitting a max-width style even without the prop
      const wrapper = mountModal({ size: 'lg' })
      await flushPromises()
      const dialog = wrapper.find('.aui-dialog')
      expect(dialog.classes()).toContain('aui-dialog-lg')
      expect(dialog.attributes('style') || '').not.toContain('max-width')
      wrapper.unmount()
    })
  })

  describe('scrollable', () => {
    it('applies aui-dialog-scrollable by default', async () => {
      // fails if the `scrollable` prop's withDefaults() default changes from true
      const wrapper = mountModal()
      await flushPromises()
      expect(wrapper.find('.aui-dialog').classes()).toContain('aui-dialog-scrollable')
      wrapper.unmount()
    })

    it('omits aui-dialog-scrollable when scrollable=false', async () => {
      // fails if the `scrollable` prop stops driving the aui-dialog-scrollable class
      const wrapper = mountModal({ scrollable: false })
      await flushPromises()
      expect(wrapper.find('.aui-dialog').classes()).not.toContain('aui-dialog-scrollable')
      wrapper.unmount()
    })
  })

  describe('close triggers', () => {
    it('emits update:modelValue(false) and close when the close button is clicked', async () => {
      // fails if handleClose stops emitting either event, or the close
      // button's @click handler is detached
      const wrapper = mountModal()
      await flushPromises()
      await wrapper.find('.aui-dialog-close').trigger('click')
      expect(wrapper.emitted('update:modelValue')).toEqual([[false]])
      expect(wrapper.emitted('close')).toHaveLength(1)
      wrapper.unmount()
    })

    it('emits update:modelValue(false) and close on Escape keydown over the overlay', async () => {
      // fails if `@keydown.esc="handleClose"` is removed from the overlay element
      const wrapper = mountModal()
      await flushPromises()
      await wrapper.find('.aui-dialog-overlay').trigger('keydown', { key: 'Escape' })
      expect(wrapper.emitted('update:modelValue')).toEqual([[false]])
      expect(wrapper.emitted('close')).toHaveLength(1)
      wrapper.unmount()
    })

    it('emits update:modelValue(false) and close on overlay click when closeOnOverlay=true (default)', async () => {
      // fails if handleOverlayClick stops calling handleClose when closeOnOverlay is true
      const wrapper = mountModal()
      await flushPromises()
      await wrapper.find('.aui-dialog-overlay').trigger('click')
      expect(wrapper.emitted('update:modelValue')).toEqual([[false]])
      expect(wrapper.emitted('close')).toHaveLength(1)
      wrapper.unmount()
    })

    it('does NOT close on Escape when closeOnEsc=false', async () => {
      // fails if a must-answer dialog (a secret shown once, #14777) can still be dismissed with Escape
      const wrapper = mountModal({ closeOnEsc: false })
      await wrapper.find('.aui-dialog-overlay').trigger('keydown', { key: 'Escape' })
      expect(wrapper.emitted('update:modelValue')).toBeUndefined()
      expect(wrapper.emitted('close')).toBeUndefined()
      wrapper.unmount()
    })

    it('does NOT close on overlay click when closeOnOverlay=false', async () => {
      // fails if handleOverlayClick stops checking props.closeOnOverlay and
      // closes unconditionally regardless of the prop
      const wrapper = mountModal({ closeOnOverlay: false })
      await flushPromises()
      await wrapper.find('.aui-dialog-overlay').trigger('click')
      expect(wrapper.emitted('update:modelValue')).toBeUndefined()
      expect(wrapper.emitted('close')).toBeUndefined()
      wrapper.unmount()
    })

    it('does not close when a click on the inner dialog bubbles toward the overlay', async () => {
      // fails if the `.stop` modifier is removed from the inner dialog's
      // @click.stop, letting any click inside the dialog bubble up and close it
      const wrapper = mountModal()
      await flushPromises()
      await wrapper.find('.aui-dialog').trigger('click')
      expect(wrapper.emitted('update:modelValue')).toBeUndefined()
      expect(wrapper.emitted('close')).toBeUndefined()
      wrapper.unmount()
    })
  })
})

const FOCUS_SLOTS = {
  default: '<button class="body-btn">Body</button>',
  actions: '<button class="cancel">Cancel</button><button class="confirm">OK</button>',
}

const dispatchTab = (el: Element, shiftKey = false) => {
  const event = new KeyboardEvent('keydown', {
    key: 'Tab',
    bubbles: true,
    cancelable: true,
    shiftKey,
  })
  el.dispatchEvent(event)
  return event
}

const getFocusables = (root: Element) =>
  Array.from(
    root.querySelectorAll<HTMLElement>(
      'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])'
    )
  )

describe('BaseModal attribute forwarding', () => {
  it('forwards consumer attributes to the dialog element, not the Teleport root', () => {
    const wrapper = mount(BaseModal, {
      props: { modelValue: true, title: 'Dialog title' },
      slots: DEFAULT_SLOTS,
      attrs: { 'data-testid': 'confirm-dialog', class: 'consumer' },
      global: { stubs: { Teleport: true, Transition: false } },
      attachTo: document.body,
    })
    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.attributes('data-testid')).toBe('confirm-dialog')
    expect(dialog.classes()).toContain('consumer')
    expect(wrapper.findAll('[data-testid="confirm-dialog"]')).toHaveLength(1)
    wrapper.unmount()
  })
})

describe('BaseModal focus trap (#5016)', () => {
  beforeEach(() => {
    document.body.replaceChildren()
  })

  it('renders the dialog with a close button and slotted content', async () => {
    const wrapper = mountModal({}, FOCUS_SLOTS)
    await settleInitialFocus(wrapper)
    const dialog = wrapper.find('[role="dialog"]')
    expect(dialog.exists()).toBe(true)
    expect(dialog.find('.aui-dialog-close').exists()).toBe(true)
    expect(dialog.find('.body-btn').exists()).toBe(true)
    wrapper.unmount()
  })

  it('Shift+Tab on the first focusable wraps focus to the last', async () => {
    const wrapper = mountModal({}, FOCUS_SLOTS)
    await settleInitialFocus(wrapper)
    const dialog = wrapper.find('[role="dialog"]').element as HTMLElement
    const focusables = getFocusables(dialog)
    expect(focusables.length).toBeGreaterThanOrEqual(2)

    const first = focusables[0]
    const last = focusables[focusables.length - 1]
    first.focus()
    expect(document.activeElement).toBe(first)

    const event = dispatchTab(dialog, true)
    expect(event.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(last)
    wrapper.unmount()
  })

  it('Tab on the last focusable wraps focus to the first', async () => {
    const wrapper = mountModal({}, FOCUS_SLOTS)
    await settleInitialFocus(wrapper)
    const dialog = wrapper.find('[role="dialog"]').element as HTMLElement
    const focusables = getFocusables(dialog)
    const first = focusables[0]
    const last = focusables[focusables.length - 1]
    last.focus()
    expect(document.activeElement).toBe(last)

    const event = dispatchTab(dialog, false)
    expect(event.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(first)
    wrapper.unmount()
  })

  it('Tab on a middle focusable uses browser default (no preventDefault)', async () => {
    const wrapper = mountModal({}, FOCUS_SLOTS)
    await settleInitialFocus(wrapper)
    const dialog = wrapper.find('[role="dialog"]').element as HTMLElement
    const focusables = getFocusables(dialog)
    // A middle element must exist: close-btn, body-btn, cancel, confirm
    expect(focusables.length).toBeGreaterThanOrEqual(3)
    const middle = focusables[1]
    middle.focus()

    const forward = dispatchTab(dialog, false)
    expect(forward.defaultPrevented).toBe(false)

    const backward = dispatchTab(dialog, true)
    expect(backward.defaultPrevented).toBe(false)
    wrapper.unmount()
  })

  it('does NOT bounce focus back when a focusable outside the dialog is clicked', async () => {
    // Regression test for the focusin snap-back that PR #4980 introduced.
    const outside = document.createElement('button')
    outside.textContent = 'Outside'
    outside.id = 'outside-btn'
    document.body.appendChild(outside)

    const wrapper = mountModal({}, FOCUS_SLOTS)
    await settleInitialFocus(wrapper)

    outside.focus()
    // Give the browser a tick, then assert focus stayed on the outside button.
    await flushPromises()
    expect(document.activeElement).toBe(outside)
    wrapper.unmount()
    outside.remove()
  })

  describe('locked', () => {
    it('turns off overlay click, Escape and the close button together', async () => {
      // fails if a must-answer dialog keeps any exit, whatever the individual props say
      const wrapper = mountModal({ locked: true, closeOnOverlay: true, closeOnEsc: true, showClose: true })
      await flushPromises()
      await wrapper.find('.aui-dialog-overlay').trigger('click')
      await wrapper.find('.aui-dialog-overlay').trigger('keydown', { key: 'Escape' })
      expect(wrapper.find('.aui-dialog-close').exists()).toBe(false)
      expect(wrapper.emitted('close')).toBeUndefined()
      wrapper.unmount()
    })

    it('ignores Escape pressed inside the dialog and keeps focus inside', async () => {
      // fails if a locked dialog closes, or lets focus escape, on Escape from a focused control
      const wrapper = mountModal({ locked: true }, FOCUS_SLOTS)
      await settleInitialFocus(wrapper)
      const inner = wrapper.find('.body-btn')
      ;(inner.element as HTMLElement).focus()
      await inner.trigger('keydown', { key: 'Escape' })
      await flushPromises()
      expect(wrapper.emitted('close')).toBeUndefined()
      expect(wrapper.emitted('update:modelValue')).toBeUndefined()
      expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
      expect(wrapper.find('[role="dialog"]').element.contains(document.activeElement)).toBe(true)
      wrapper.unmount()
    })

    it('leaves every exit on when not locked', async () => {
      // contrast case: fails if locked defaults to true or leaks into ordinary dialogs
      const wrapper = mountModal()
      expect(wrapper.find('.aui-dialog-close').exists()).toBe(true)
      await wrapper.find('.aui-dialog-overlay').trigger('keydown', { key: 'Escape' })
      expect(wrapper.emitted('close')).toHaveLength(1)
      wrapper.unmount()
    })
  })

  describe('subtitle slot', () => {
    it('renders block content under the title, outside the <h3>', () => {
      // fails if a subtitle has to go inside the title slot, i.e. a <p> inside an <h3> (#14777)
      const wrapper = mountModal({}, { ...DEFAULT_SLOTS, subtitle: '<p class="sub">node-01</p>' })
      const sub = wrapper.find('.aui-dialog-subtitle .sub')
      expect(sub.exists()).toBe(true)
      expect(wrapper.find('h3 .sub').exists()).toBe(false)
      wrapper.unmount()
    })

    it('renders no subtitle wrapper when the slot is absent', () => {
      // contrast case: fails if an empty subtitle box is always rendered
      const wrapper = mountModal()
      expect(wrapper.find('.aui-dialog-subtitle').exists()).toBe(false)
      wrapper.unmount()
    })
  })
})

describe('BaseModal focus restore (#14777)', () => {
  beforeEach(() => {
    document.body.replaceChildren()
  })

  function addOpener(): HTMLButtonElement {
    const opener = document.createElement('button')
    opener.textContent = 'Open'
    document.body.appendChild(opener)
    opener.focus()
    return opener
  }

  it('returns focus to the element that opened it when modelValue goes false', async () => {
    // fails if useFocusRestore is unwired from BaseModal or saves after focus has moved inside
    const opener = addOpener()
    const wrapper = mountModal({ modelValue: false })
    await wrapper.setProps({ modelValue: true })
    await settleInitialFocus(wrapper)
    const inner = wrapper.find('.body-btn').element as HTMLElement
    inner.focus()
    expect(document.activeElement).toBe(inner)

    await wrapper.setProps({ modelValue: false })
    await flushPromises()
    expect(document.activeElement).toBe(opener)
    wrapper.unmount()
  })

  it('returns focus to the opener after Escape closes it through v-model', async () => {
    const opener = addOpener()
    // safe: the handler only runs on Escape, long after mount() has assigned `wrapper`
    const wrapper = mountModal({ modelValue: false, 'onUpdate:modelValue': (v: boolean) => wrapper.setProps({ modelValue: v }) })
    await wrapper.setProps({ modelValue: true })
    await settleInitialFocus(wrapper)
    const inner = wrapper.find('.body-btn')
    ;(inner.element as HTMLElement).focus()
    await inner.trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(document.activeElement).toBe(opener)
    wrapper.unmount()
  })
})
