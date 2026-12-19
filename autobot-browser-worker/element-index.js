// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
'use strict';

/**
 * Indexed interactive-element helpers (#11537).
 *
 * The chat LLM used to invent CSS selectors from imagination
 * (`click({"selector": "button#submit"})` against a page it cannot see).
 * OpenManus's fix — numbering every interactive element so the model picks
 * a target from a menu it can see (`click_element index=12`) — is mirrored
 * here.
 *
 * Only the browser-worker process holds the real Playwright `Page`, so
 * indexing (and resolving an index back to an actionable locator) happens
 * here rather than in `services/web_pipeline/snapshot.py` (which captures
 * the accessibility tree of a *different* Playwright subsystem —
 * `research_browser_manager`, an in-process Python page used by the
 * research/scraping-template tools, not the chat tool_handler path). The
 * two stay conceptually aligned (interactive-role filtering, stable index)
 * without literally sharing code across the Python/Node boundary.
 *
 * Kept free of any Playwright import — like session-store.js — so the
 * resolution logic can be unit tested with `node --test` and a fake `page`.
 */

const DEFAULT_MAX_ELEMENTS = parseInt(process.env.BROWSER_STATE_MAX_ELEMENTS || '50', 10);

// Executed in-page via page.evaluate(INDEX_ELEMENTS_SCRIPT, maxElements).
// Walks interactive elements in document order and builds a unique xpath
// locator per element (Playwright's `xpath=` selector prefix), so each
// returned entry is directly clickable/fillable server-side. Playwright's
// Node evaluate() accepts a function source string, matching the pattern
// already used for `_JS_COLLECT_REGIONS` in api/playwright.py.
// The one role/name derivation, in-page. The menu script and the action-time re-check (#23348) both embed this
// exact source, so what the approver was shown and what is re-verified on the live node cannot drift apart.
const DESCRIBE_ELEMENT_SRC = `(el) => {
  const role = el.getAttribute('role') || el.tagName.toLowerCase();
  const name = (el.textContent || '').trim().slice(0, 120)
    || el.getAttribute('aria-label') || el.getAttribute('placeholder')
    || el.getAttribute('value') || el.getAttribute('alt') || '';
  return { role, name };
}`;

// Executed in-page via handle.evaluate(LIVE_ELEMENT_SCRIPT): the role/name of the pinned node itself.
const LIVE_ELEMENT_SCRIPT = `(el) => (${DESCRIBE_ELEMENT_SRC})(el)`;

const INDEX_ELEMENTS_SCRIPT = `(maxElements) => {
  const describeElement = ${DESCRIBE_ELEMENT_SRC};
  const INTERACTIVE_SELECTOR = [
    'a[href]', 'button', 'input', 'select', 'textarea',
    '[role="button"]', '[role="link"]', '[role="checkbox"]', '[role="radio"]',
    '[role="tab"]', '[role="menuitem"]', '[role="switch"]', '[role="combobox"]',
    '[role="searchbox"]', '[role="textbox"]', '[onclick]', '[contenteditable="true"]',
  ].join(',');
  const candidates = Array.from(document.querySelectorAll(INTERACTIVE_SELECTOR));
  const results = [];
  for (const el of candidates) {
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) continue;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') continue;
    if (el.disabled) continue;
    let xpath = '';
    let node = el;
    while (node && node !== document.body) {
      const tag = node.tagName.toLowerCase();
      const siblingIndex = Array.from(node.parentElement ? node.parentElement.children : [])
        .filter((c) => c.tagName === node.tagName).indexOf(node) + 1;
      xpath = '/' + tag + '[' + siblingIndex + ']' + xpath;
      node = node.parentElement;
    }
    xpath = '/html/body' + xpath;
    const { role, name } = describeElement(el);
    results.push({ role, name, tag: el.tagName.toLowerCase(), selector: 'xpath=' + xpath });
    if (results.length >= maxElements) break;
  }
  return results;
}`;

/**
 * Capture the numbered interactive-element menu for `page`.
 * @param {object} page - Playwright Page (or a test double exposing `.evaluate`).
 * @param {number} [maxElements]
 * @returns {Promise<Array<{index:number, role:string, name:string, tag:string, selector:string}>>}
 */
async function collectIndexedElements(page, maxElements = DEFAULT_MAX_ELEMENTS) {
  const elements = await page.evaluate(INDEX_ELEMENTS_SCRIPT, maxElements);
  return elements.map((el, index) => ({ index, ...el }));
}

/**
 * Name normalisation for the index binding (#23348). Both the name the caller approved and the name the live
 * element carries are compared after the same two steps and nothing else: every run of whitespace becomes one
 * space, then the ends are trimmed. The comparison is exact and case-sensitive, because the browser_state menu the
 * caller copied the name from does not fold case either. A non-string normalises to '' (and '' never matches).
 * @param {*} value
 * @returns {string}
 */
function normalizeElementName(value) {
  return typeof value === 'string' ? value.replace(/\s+/g, ' ').trim() : '';
}

const PAGE_CHANGED_HINT = 'The page changed since browser_state was read; nothing was done. Call browser_state again.';

/** The binding the caller approved, lifted from the raw tool params (the one place the param names are mapped). */
function bindingFromParams(params) {
  return { expectedCount: params.expected_element_count, role: params.role, name: params.name };
}

/** Why `binding` does not match `target`, or null when the element is the one that was approved. Fail closed. */
function bindingMismatch(target, binding) {
  const role = typeof binding.role === 'string' ? binding.role.trim() : '';
  const name = normalizeElementName(binding.name);
  if (!role || !name) {
    return 'role and name of the element are required.';
  }
  const liveRole = typeof target.role === 'string' ? target.role.trim() : '';
  if (!liveRole || liveRole !== role || normalizeElementName(target.name) !== name) {
    return `element [${target.index}] is no longer the approved ${role} "${name}".`;
  }
  return null;
}

/**
 * Resolve an `index` param against a freshly-collected element list. Pure/no I/O: the index never reaches the
 * DOM directly, it is translated to a concrete locator here first.
 *
 * The index is a position, not an identity, so the call must carry what the approver was shown (#23348):
 * `binding.expectedCount` (the element count of the browser_state it was chosen against, REQUIRED), and the
 * element's `role` and `name` (REQUIRED). The action is refused, never retried, unless the count is unchanged
 * and the element now at `index` has that role and that normalised name. The refusal never echoes page text.
 *
 * @param {Array<object>} elements - Result of collectIndexedElements().
 * @param {*} index - The raw `index` param from the tool call.
 * @param {{expectedCount:*, role:*, name:*}} binding - See bindingFromParams().
 * @returns {{element:object}|{error:string}}
 */
function resolveElementByIndex(elements, index, binding) {
  if (typeof index !== 'number' || !Number.isInteger(index)) {
    return { error: 'index must be an integer' };
  }
  const { expectedCount } = binding || {};
  if (typeof expectedCount !== 'number' || !Number.isInteger(expectedCount)) {
    return { error: `expected_element_count is required. ${PAGE_CHANGED_HINT}` };
  }
  if (expectedCount !== elements.length) {
    return {
      error: `Page changed (expected ${expectedCount} elements, found ${elements.length}). ${PAGE_CHANGED_HINT}`,
    };
  }
  const target = elements[index];
  if (!target) {
    return { error: `Index ${index} out of range (${elements.length} elements)` };
  }
  const mismatch = bindingMismatch(target, binding);
  return mismatch ? { error: `Page changed: ${mismatch} ${PAGE_CHANGED_HINT}` } : { element: target };
}

const DEFAULT_LIVE_CHECK_TIMEOUT_MS = 5000;
// setTimeout's ceiling: a larger delay overflows and fires at once (TimeoutOverflowWarning).
const MAX_TIMER_DELAY_MS = 2147483647;

/** The action-time re-check timeout from the env; non-numeric, non-positive or over the timer ceiling: the default. */
function liveCheckTimeoutMs(env = process.env) {
  const raw = String(env.AUTOBOT_BROWSER_LIVE_CHECK_TIMEOUT_MS || '').trim();
  const parsed = /^\d+$/.test(raw) ? Number(raw) : NaN;
  return Number.isFinite(parsed) && parsed > 0 && parsed <= MAX_TIMER_DELAY_MS ? parsed : DEFAULT_LIVE_CHECK_TIMEOUT_MS;
}

const REVERIFY_FAILED = (index) =>
  `Page changed: element [${index}] could not be re-verified. ${PAGE_CHANGED_HINT}`;

/** *work* settled within *ms*, else a rejection; the timer is always cleared. */
async function withLiveDeadline(work, ms) {
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error('live re-check timed out')), ms);
  });
  try {
    return await Promise.race([work, deadline]);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Close the check-to-act window (#23348). The menu snapshot was verified against the binding, but the action runs on
 * a positional xpath, so the node can change in between. Re-read role/name from the pinned node itself (same
 * derivation as the menu) and run the same bindingMismatch on it. Fails closed: an unreadable node is a refusal.
 * @param {object} handle - Playwright ElementHandle (or a test double exposing `.evaluate`).
 * @param {object} element - The resolved menu entry (supplies the index for the refusal text).
 * @param {{role:*, name:*}} binding - See bindingFromParams().
 * @param {object} [env] - Environment for the re-check timeout.
 * @returns {Promise<string|null>} A refusal message (never live page text), or null when still the approved element.
 */
async function liveBindingMismatch(handle, element, binding, env = process.env) {
  let live;
  try {
    live = await withLiveDeadline(handle.evaluate(LIVE_ELEMENT_SCRIPT), liveCheckTimeoutMs(env));
  } catch (err) {
    return REVERIFY_FAILED(element.index);
  }
  const mismatch = bindingMismatch({ index: element.index, ...live }, binding);
  return mismatch ? `Page changed: ${mismatch} ${PAGE_CHANGED_HINT}` : null;
}

/** Pin ONE node for check and act: the handle, or null when the selector no longer resolves (fail closed). */
async function pinElement(page, selector) {
  try {
    return await page.locator(selector).elementHandle({ timeout: liveCheckTimeoutMs() });
  } catch (err) {
    return null;
  }
}

/**
 * The single entry for all four index actions: fresh menu, count/role/name binding on the snapshot, then the
 * action-time re-check on one pinned element handle. Act only on the returned `handle`, and dispose it afterwards.
 * @param {object} page - Playwright Page.
 * @param {object} params - Raw tool params.
 * @returns {Promise<{element:object, handle:object}|{error:string}>}
 */
async function resolveLiveIndexTarget(page, params) {
  const elements = await collectIndexedElements(page);
  const binding = bindingFromParams(params);
  const resolved = resolveElementByIndex(elements, params.index, binding);
  if (resolved.error) {
    return resolved;
  }
  const handle = await pinElement(page, resolved.element.selector);
  if (!handle) {
    return { error: REVERIFY_FAILED(resolved.element.index) };
  }
  const error = await liveBindingMismatch(handle, resolved.element, binding);
  if (error) {
    await handle.dispose().catch(() => {});
    return { error };
  }
  return { element: resolved.element, handle };
}

/*
 * Navigate excerpt (#21772). It lives here because this module is already shipped by every deploy path, which copy the
 * worker's local modules by explicit list; a new file would be missing there and the worker would not start.
 * One cap, shared with the backend: AUTOBOT_BROWSER_NAVIGATE_EXCERPT_MAX_CHARS (registered once, read by both).
 */
const DEFAULT_EXCERPT_MAX_CHARS = 1500;
const DEFAULT_EXCERPT_TIMEOUT_MS = 2000;

/** The cap from the environment; a non-numeric or non-positive value yields the default. */
function excerptCap(env = process.env) {
  const parsed = parseInt(env.AUTOBOT_BROWSER_NAVIGATE_EXCERPT_MAX_CHARS || '', 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_EXCERPT_MAX_CHARS;
}

/** The deadline from the environment; a non-numeric or non-positive value yields the default. */
function excerptTimeoutMs(env = process.env) {
  const parsed = parseInt(env.AUTOBOT_BROWSER_NAVIGATE_EXCERPT_TIMEOUT_MS || '', 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_EXCERPT_TIMEOUT_MS;
}

/** *work* settled within *ms*, else null: a page whose innerText getter never settles cannot hold the caller. */
function withDeadline(work, ms) {
  let timer;
  const deadline = new Promise((resolve) => {
    timer = setTimeout(() => resolve(null), ms);
  });
  return Promise.race([work, deadline]).finally(() => clearTimeout(timer));
}

/** Whitespace-collapsed visible text of the page, capped; '' when the page cannot be read in time. */
async function pageExcerpt(page, cap = excerptCap(), timeoutMs = excerptTimeoutMs()) {
  try {
    const read = page.evaluate(() => (document.body ? document.body.innerText : ''));
    read.catch(() => {}); // a read that loses the race may still reject later; that must not go unhandled
    const text = await withDeadline(read, timeoutMs);
    return String(text || '').replace(/\s+/g, ' ').trim().slice(0, cap);
  } catch (err) {
    // The excerpt is a convenience: a page that cannot be read must never fail the navigation itself.
    return '';
  }
}

module.exports = {
  DEFAULT_EXCERPT_MAX_CHARS,
  DEFAULT_EXCERPT_TIMEOUT_MS,
  excerptCap,
  excerptTimeoutMs,
  pageExcerpt,
  DEFAULT_MAX_ELEMENTS,
  INDEX_ELEMENTS_SCRIPT,
  collectIndexedElements,
  resolveElementByIndex,
  normalizeElementName,
  bindingFromParams,
  liveBindingMismatch,
  resolveLiveIndexTarget,
  LIVE_ELEMENT_SCRIPT,
  DESCRIBE_ELEMENT_SRC,
  liveCheckTimeoutMs,
  DEFAULT_LIVE_CHECK_TIMEOUT_MS,
};
