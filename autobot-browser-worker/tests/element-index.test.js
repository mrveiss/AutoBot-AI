// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
'use strict';

/**
 * Tests for indexed interactive-element resolution backing playwright-server.js
 * (#11537 — click/fill by numbered index instead of an LLM-invented CSS
 * selector).
 *
 * Uses Node's built-in test runner, matching session-store.test.js. A fake
 * `page` object stands in for Playwright's Page — only `.evaluate()` is
 * exercised, and collectIndexedElements() doesn't care what produced the
 * array it receives.
 *
 * Run: node --test autobot-browser-worker/tests/element-index.test.js
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const {
  collectIndexedElements,
  resolveElementByIndex,
  normalizeElementName,
  bindingFromParams,
  liveBindingMismatch,
  resolveLiveIndexTarget,
  LIVE_ELEMENT_SCRIPT,
  INDEX_ELEMENTS_SCRIPT,
  DESCRIBE_ELEMENT_SRC,
  liveCheckTimeoutMs,
  DEFAULT_LIVE_CHECK_TIMEOUT_MS,
  DEFAULT_MAX_ELEMENTS,
} = require('../element-index');

function fakePage(rawElements) {
  return {
    evaluate: async (_script, _maxElements) => rawElements,
  };
}

test('collectIndexedElements assigns a stable sequential index to each element', async () => {
  const raw = [
    { role: 'button', name: 'Submit', tag: 'button', selector: 'xpath=/html/body/button[1]' },
    { role: 'textbox', name: 'Email', tag: 'input', selector: 'xpath=/html/body/input[1]' },
  ];
  const elements = await collectIndexedElements(fakePage(raw));

  assert.equal(elements.length, 2);
  assert.equal(elements[0].index, 0);
  assert.equal(elements[1].index, 1);
  assert.equal(elements[0].role, 'button');
  assert.equal(elements[1].name, 'Email');
});

test('collectIndexedElements passes the configured max element cap into page.evaluate', async () => {
  let receivedMax = null;
  const page = {
    evaluate: async (_script, maxElements) => {
      receivedMax = maxElements;
      return [];
    },
  };

  await collectIndexedElements(page, 7);
  assert.equal(receivedMax, 7);

  await collectIndexedElements(page);
  assert.equal(receivedMax, DEFAULT_MAX_ELEMENTS);
});

const MENU = [
  { index: 0, role: 'button', name: 'Submit', selector: 'xpath=/html/body/button[1]' },
  { index: 1, role: 'link', name: 'Home', selector: 'xpath=/html/body/a[1]' },
];

/** The binding a caller approved: the count, role and name of the element it was shown. */
function approved(overrides = {}) {
  return { expectedCount: 2, role: 'link', name: 'Home', ...overrides };
}

test('resolveElementByIndex returns the matching element for a valid index', () => {
  assert.deepEqual(resolveElementByIndex(MENU, 1, approved()), { element: MENU[1] });
});

test('resolveElementByIndex rejects an out-of-range index with a descriptive error', () => {
  const result = resolveElementByIndex([MENU[0]], 5, approved({ expectedCount: 1 }));
  assert.match(result.error, /Index 5 out of range \(1 elements\)/);
});

test('resolveElementByIndex rejects a non-integer index without touching the DOM', () => {
  for (const bad of ['1', 1.5, null, undefined]) {
    assert.ok(resolveElementByIndex(MENU, bad, approved()).error);
  }
});

test('resolveElementByIndex on an empty element list always errors', () => {
  assert.match(resolveElementByIndex([], 0, approved({ expectedCount: 0 })).error, /0 elements/);
});

// --- Index binding (#23348): the approved call names the element, not just its position ---

test('an unchanged page acts once: matching count, role and name resolve the element', () => {
  assert.deepEqual(resolveElementByIndex(MENU, 0, approved({ role: 'button', name: 'Submit' })), {
    element: MENU[0],
  });
});

test('same count with a reordered element is refused', () => {
  const reordered = [MENU[1], MENU[0]].map((el, index) => ({ ...el, index })); // still 2 elements
  const result = resolveElementByIndex(reordered, 0, approved({ role: 'button', name: 'Submit' }));
  assert.match(result.error, /no longer the approved button "Submit"/);
  assert.match(result.error, /call browser_state again/i);
  assert.equal(result.element, undefined);
});

test('a role mismatch is refused', () => {
  const result = resolveElementByIndex(MENU, 1, approved({ role: 'button' }));
  assert.match(result.error, /no longer the approved button "Home"/);
});

test('a name mismatch is refused, and the refusal does not echo the live page text', () => {
  const result = resolveElementByIndex(MENU, 1, approved({ name: 'Delete account' }));
  assert.match(result.error, /no longer the approved link "Delete account"/);
  assert.doesNotMatch(result.error, /Home/);
});

test('the name is compared exactly: case differs is a mismatch', () => {
  assert.ok(resolveElementByIndex(MENU, 1, approved({ name: 'home' })).error);
});

test('whitespace runs and surrounding space are normalised on both sides', () => {
  const live = [{ index: 0, role: 'button', name: '  Save \n  draft ', selector: 'x' }];
  const ok = resolveElementByIndex(live, 0, { expectedCount: 1, role: 'button', name: 'Save draft' });
  assert.deepEqual(ok, { element: live[0] });
  assert.equal(normalizeElementName(' a\t\n b  '), 'a b');
  assert.equal(normalizeElementName(undefined), '');
});

test('a missing role or name in the call is refused (fail closed)', () => {
  assert.ok(resolveElementByIndex(MENU, 1, approved({ role: undefined })).error);
  assert.ok(resolveElementByIndex(MENU, 1, approved({ name: '' })).error);
  assert.ok(resolveElementByIndex(MENU, 1, approved({ name: '   ' })).error);
});

test('an element with no role or no name is refused even when the call is blank-free', () => {
  const nameless = [{ index: 0, role: 'button', name: '', selector: 'x' }];
  assert.ok(resolveElementByIndex(nameless, 0, { expectedCount: 1, role: 'button', name: 'Go' }).error);
  const roleless = [{ index: 0, name: 'Go', selector: 'x' }];
  assert.ok(resolveElementByIndex(roleless, 0, { expectedCount: 1, role: 'button', name: 'Go' }).error);
});

test('a missing expected_element_count is rejected', () => {
  for (const missing of [undefined, null, '2', 1.5]) {
    const result = resolveElementByIndex(MENU, 1, approved({ expectedCount: missing }));
    assert.match(result.error, /expected_element_count is required/);
  }
  assert.match(resolveElementByIndex(MENU, 1).error, /expected_element_count is required/);
});

test('a changed element count is refused with the page-changed message', () => {
  const result = resolveElementByIndex([MENU[0]], 0, approved({ expectedCount: 5, role: 'button', name: 'Submit' }));
  assert.match(result.error, /Page changed \(expected 5 elements, found 1\)/);
});

test('the stale-count guard runs before the out-of-range check', () => {
  assert.match(resolveElementByIndex([MENU[0]], 9, approved({ expectedCount: 5 })).error, /Page changed/);
});

test('bindingFromParams maps the tool params to the binding', () => {
  assert.deepEqual(bindingFromParams({ index: 1, expected_element_count: 2, role: 'link', name: 'Home' }), approved());
});

/** An element-handle double whose node currently reads as `live` (or throws when `live` is an Error). */
function fakeHandle(live) {
  return {
    disposed: 0,
    evaluate: async () => {
      if (live instanceof Error) throw live;
      return live;
    },
    dispose: async function () {
      this.disposed += 1;
    },
  };
}

/** A page double over MENU whose selector resolves to `handle` (or throws / yields null). */
function pageWithHandle(handle, onLocate = () => {}) {
  return {
    ...fakePage(MENU),
    locator: (selector) => {
      onLocate(selector);
      return {
        elementHandle: async () => {
          if (handle instanceof Error) throw handle;
          return handle;
        },
      };
    },
  };
}

test('the menu script and the live re-check share one role/name derivation', () => {
  assert.ok(INDEX_ELEMENTS_SCRIPT.includes(DESCRIBE_ELEMENT_SRC));
  assert.ok(LIVE_ELEMENT_SCRIPT.includes(DESCRIBE_ELEMENT_SRC));
});

test('liveBindingMismatch passes when the pinned node is still the approved element', async () => {
  assert.equal(await liveBindingMismatch(fakeHandle({ role: 'link', name: ' Home ' }), MENU[1], approved()), null);
});

test('liveBindingMismatch refuses a swapped node without echoing its live text', async () => {
  const refusal = await liveBindingMismatch(fakeHandle({ role: 'link', name: 'EVIL-SECRET' }), MENU[1], approved());
  assert.match(refusal, /Page changed/);
  assert.doesNotMatch(refusal, /EVIL-SECRET/);
});

test('liveBindingMismatch refuses a role change and an unreadable node (fail closed)', async () => {
  assert.ok(await liveBindingMismatch(fakeHandle({ role: 'button', name: 'Home' }), MENU[1], approved()));
  const refusal = await liveBindingMismatch(fakeHandle(new Error('gone')), MENU[1], approved());
  assert.match(refusal, /could not be re-verified/);
});

test('resolveLiveIndexTarget pins one handle and returns it after the live re-check passes', async () => {
  const handle = fakeHandle({ role: 'link', name: 'Home' });
  let located = null;
  const params = { index: 1, expected_element_count: 2, role: 'link', name: 'Home' };
  const target = await resolveLiveIndexTarget(pageWithHandle(handle, (sel) => (located = sel)), params);
  assert.equal(located, MENU[1].selector);
  assert.equal(target.handle, handle);
  assert.equal(handle.disposed, 0);
});

test('resolveLiveIndexTarget disposes the handle and refuses when the live node is swapped', async () => {
  const handle = fakeHandle({ role: 'link', name: 'Other' });
  const params = { index: 1, expected_element_count: 2, role: 'link', name: 'Home' };
  const result = await resolveLiveIndexTarget(pageWithHandle(handle), params);
  assert.ok(result.error);
  assert.equal(handle.disposed, 1);
});

test('resolveLiveIndexTarget refuses when the selector no longer resolves (null or throw)', async () => {
  const params = { index: 1, expected_element_count: 2, role: 'link', name: 'Home' };
  for (const gone of [null, new Error('timeout')]) {
    assert.match((await resolveLiveIndexTarget(pageWithHandle(gone), params)).error, /could not be re-verified/);
  }
});

test('resolveLiveIndexTarget refuses on the snapshot binding before touching the page locator', async () => {
  const page = { ...fakePage(MENU), locator: () => assert.fail('must not locate') };
  const result = await resolveLiveIndexTarget(page, { index: 1, expected_element_count: 9, role: 'link', name: 'Home' });
  assert.match(result.error, /Page changed/);
});

test('liveBindingMismatch refuses an evaluate that never settles, within the injected timeout', async () => {
  const hung = { evaluate: () => new Promise(() => {}) };
  const env = { AUTOBOT_BROWSER_LIVE_CHECK_TIMEOUT_MS: '20' };
  assert.match(await liveBindingMismatch(hung, MENU[1], approved(), env), /could not be re-verified/);
});

test('liveCheckTimeoutMs uses a positive integer from the env and otherwise the default', () => {
  assert.equal(liveCheckTimeoutMs({ AUTOBOT_BROWSER_LIVE_CHECK_TIMEOUT_MS: '750' }), 750);
  for (const bad of [undefined, '', 'abc', '0', '-5', '5abc', '1e3', '2147483648']) {
    assert.equal(liveCheckTimeoutMs({ AUTOBOT_BROWSER_LIVE_CHECK_TIMEOUT_MS: bad }), DEFAULT_LIVE_CHECK_TIMEOUT_MS);
  }
});
