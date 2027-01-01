// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Rendered text-on-primary contrast (#21745): six labels, each under the five themes and under
 * the eight accents in light and dark. Each label writes its ratio table to contrast-report/,
 * also when it fails.
 */
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { expect, test, type Locator, type Page } from '@playwright/test';
import { EFFECTIVE_THEMES, colorSchemeFor } from '../../../libs/autobot-ui/src/composables/themeScheme';
import { CHAT_MESSAGE, CHAT_TITLE, openView, stubBackend } from './fixtures';
import { measureLabel, waitUntilSettled, type Measurement } from './measure';

const ACCENTS_CSS = new URL('../../src/assets/css/themes/accents.css', import.meta.url);
const ACCENTS = [...new Set(Array.from(readFileSync(ACCENTS_CSS, 'utf-8').matchAll(/\[data-accent="(\w+)"\]/g), (m) => m[1]))];
const ACCENTED_THEMES = ['light', 'dark'] as const;

interface Combination {
  theme: (typeof EFFECTIVE_THEMES)[number];
  /** null = the theme's own primary, no `data-accent` attribute. */
  accent: string | null;
}

const COMBINATIONS: Combination[] = [
  ...EFFECTIVE_THEMES.map((theme) => ({ theme, accent: null })),
  ...ACCENTED_THEMES.flatMap((theme) => ACCENTS.map((accent) => ({ theme, accent }))),
];

/** One action on the way to a label; its failure names it. */
async function step<T>(name: string, action: () => Promise<T>): Promise<T> {
  try {
    return await action();
  } catch (error) {
    throw new Error(`step "${name}" failed: ${String(error)}`);
  }
}

const open = (page: Page, path: string): Promise<void> => step(`open ${path}`, () => openView(page, path));
const click = (name: string, target: Locator): Promise<void> => step(`click ${name}`, () => target.click());

interface Label {
  /** The control that carries the label, as a failure names it. */
  control: string;
  reach: (page: Page) => Promise<Locator>;
}

/** Each named view, and how its one label on the primary fill is brought on screen. */
const LABELS: Record<string, Label> = {
  'about-brand-tile': {
    control: 'brand tile of the About view',
    reach: async (page) => {
      await open(page, '/about');
      return page.locator('.about-view .bg-autobot-primary > span');
    },
  },
  'marketplace-count-badge': {
    control: 'count badge of the "installed only" filter',
    reach: async (page) => {
      await open(page, '/plugins/marketplace');
      await click('the "installed only" filter', page.locator('.btn-filter-toggle'));
      return page.locator('.btn-filter-toggle.active .count-badge');
    },
  },
  'mobile-nav-active-row': {
    control: 'active row of the mobile navigation panel',
    reach: async (page) => {
      await page.setViewportSize({ width: 390, height: 844 });
      await open(page, '/chat');
      await click('the mobile menu button', page.locator('button[aria-controls="mobile-nav"]'));
      return page.locator('#mobile-nav a.bg-autobot-primary > span');
    },
  },
  'profile-menu-avatar': {
    control: 'avatar button of the profile menu',
    reach: async (page) => {
      await open(page, '/about');
      return page.getByTestId('profile-menu-trigger');
    },
  },
  'system-status-primary-button': {
    control: 'primary button of the System status dialog',
    reach: async (page) => {
      await open(page, '/about');
      await click('the profile avatar', page.getByTestId('profile-menu-trigger'));
      await click('"System status" in the profile menu', page.getByTestId('profile-menu-status'));
      return page.getByRole('dialog').locator('button.bg-autobot-primary');
    },
  },
  'chat-user-message': {
    control: 'text of the user message in the chat',
    reach: async (page) => {
      await open(page, '/chat');
      await click('the chat in the sidebar', page.locator('.chat-session-row').filter({ hasText: CHAT_TITLE }));
      return page.locator('.user-message .message-text').filter({ hasText: CHAT_MESSAGE });
    },
  },
};

/** The one label of a view, on screen and at its final look; a failure names the view and the control. */
async function reachLabel(page: Page, name: string, { control, reach }: Label): Promise<Locator> {
  const label = await step(`reach the ${control} (${name})`, () => reach(page));
  const what = `${name}: the ${control}`;
  const missing = `${what} is not on screen at ${page.url()}; a stub may not cover what this view asks for`;
  await expect(label, missing).toHaveCount(1);
  await expect(label, missing).toBeVisible();
  await waitUntilSettled(label, what);
  return label;
}

/** The attributes useTheme puts on the root: what every theme and accent rule keys on. */
async function applyCombination(page: Page, { theme, accent }: Combination): Promise<void> {
  await page.evaluate(
    ([name, preset, scheme]) => {
      const root = document.documentElement;
      root.setAttribute('data-theme', name!);
      root.style.colorScheme = scheme!;
      if (preset) root.setAttribute('data-accent', preset);
      else root.removeAttribute('data-accent');
    },
    [theme, accent, colorSchemeFor(theme)],
  );
}

const hex = (rgb: readonly number[]): string => `#${rgb.map((v) => v.toString(16).padStart(2, '0')).join('')}`;

function row({ theme, accent }: Combination, m: Measurement): string {
  const verdict = m.ratio >= m.required ? 'pass' : 'FAIL';
  return `| ${theme} | ${accent ?? 'theme'} | ${hex(m.text)} | ${hex(m.background)} | ${m.ratio.toFixed(2)} | ${m.required} | ${verdict} |`;
}

function writeTable(name: string, rows: string[]): void {
  mkdirSync('contrast-report', { recursive: true });
  const head = [`## ${name}`, '', '| theme | accent | text | background | ratio | required | verdict |', '|---|---|---|---|---|---|---|'];
  writeFileSync(`contrast-report/${name}.md`, [...head, ...rows, ''].join('\n'), 'utf-8');
}

/** One table row, and the reason the combination fails, if it does. An unmeasurable label is a failure. */
async function check(page: Page, label: Locator, combination: Combination): Promise<{ line: string; fault?: string }> {
  const id = `${combination.theme}/${combination.accent ?? 'theme'}`;
  await applyCombination(page, combination);
  try {
    const m = await measureLabel(label, combination.theme);
    const line = row(combination, m);
    if (hex(m.background) !== hex(m.primary)) return { line, fault: `${id}: not on the primary fill (${hex(m.primary)})` };
    return { line, fault: m.ratio >= m.required ? undefined : `${id}: ${m.ratio.toFixed(2)} < ${m.required}` };
  } catch (error) {
    const reason = String(error).split('\n')[0];
    return { line: `| ${combination.theme} | ${combination.accent ?? 'theme'} | - | - | - | - | ${reason} |`, fault: `${id}: ${reason}` };
  }
}

test.beforeEach(async ({ page }) => {
  await stubBackend(page);
});

test('the matrix is the five themes and the eight accents in light and dark', () => {
  expect(ACCENTS).toHaveLength(8);
  expect(COMBINATIONS).toHaveLength(5 + 2 * 8);
});

for (const [name, entry] of Object.entries(LABELS)) {
  test(`${name} is readable under every theme and accent`, async ({ page }) => {
    const label = await reachLabel(page, name, entry);
    await page.mouse.move(0, 0);
    const results: { line: string; fault?: string }[] = [];
    try {
      for (const combination of COMBINATIONS) results.push(await check(page, label, combination));
    } finally {
      writeTable(name, results.map((result) => result.line));
    }
    expect(results, 'every combination was measured').toHaveLength(COMBINATIONS.length);
    expect(results.flatMap((result) => result.fault ?? [])).toEqual([]);
  });
}

test.describe('controls: the check reports a fault it is shown', () => {
  test('white on a pale primary is reported as a fault in the running app', async ({ page }) => {
    await open(page, '/about');
    await page.addStyleTag({ content: ':root { --color-primary: #bfdbfe !important; --text-on-primary: #ffffff !important; }' });
    const label = page.locator('.about-view .bg-autobot-primary > span');
    const result = await check(page, label, { theme: 'light', accent: null });
    expect(result.fault).toMatch(/^light\/theme: 1\.\d\d < 4\.5$/);
    expect(result.line).toContain('| #ffffff | #bfdbfe |');
    expect(result.line).toContain('| FAIL |');
  });

  test('a translucent label is composited before it is judged', async ({ page }) => {
    await page.setContent('<div style="background:#000"><span style="color:rgba(255,255,255,0.5)">label</span></div>');
    const m = await measureLabel(page.locator('span'), 'light');
    expect(m.text[0]).toBeGreaterThan(120);
    expect(m.text[0]).toBeLessThan(136);
  });

  test('a gradient behind a label is an error, not a pass', async ({ page }) => {
    await page.setContent('<div style="background:linear-gradient(#000,#fff)"><span>label</span></div>');
    await expect(measureLabel(page.locator('span'), 'light')).rejects.toThrow('background image');
  });
});
