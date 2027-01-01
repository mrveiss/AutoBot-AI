// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What the browser paints for one label (#21745): its text colour and the background behind it.
 * Both are composited on a 1x1 canvas, so the browser itself reads every colour syntax (rgb,
 * oklch, color-mix results) and does the alpha blending. Anything this cannot measure honestly
 * throws: a background image or gradient, an opacity below 1, no opaque fill, an unknown colour.
 */
import { expect, type Locator } from '@playwright/test';
import { contrastRatio, requiredRatio, type Rgb } from '../../src/test/wcagContrast';

export interface Painted {
  text: Rgb;
  background: Rgb;
  /** The theme's primary fill as resolved on this page: the background a label must sit on. */
  primary: Rgb;
  fontSizePx: number;
  fontWeight: number;
}

export interface Measurement extends Painted {
  ratio: number;
  required: number;
}

/** Runs in the page, so it uses nothing from this module. */
function paintedColours(element: Element): Painted {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 1;
  const context = canvas.getContext('2d', { willReadFrequently: true })!;
  const paint = (colour: string): void => {
    context.fillStyle = '#010203';
    context.fillStyle = colour;
    if (context.fillStyle === '#010203') throw new Error(`cannot read the colour "${colour}"`);
    context.fillRect(0, 0, 1, 1);
  };
  const pixel = (): number[] => Array.from(context.getImageData(0, 0, 1, 1).data);
  const layers: string[] = [];
  let opaque = false;
  for (let node: Element | null = element; node; node = node.parentElement) {
    const style = getComputedStyle(node);
    if (Number(style.opacity) < 1) throw new Error(`opacity ${style.opacity} on <${node.localName}>`);
    if (opaque) continue;
    if (style.backgroundImage !== 'none') throw new Error(`background image on <${node.localName}>`);
    context.clearRect(0, 0, 1, 1);
    paint(style.backgroundColor);
    const alpha = pixel()[3];
    if (alpha > 0) layers.unshift(style.backgroundColor);
    opaque = alpha === 255;
  }
  if (!opaque) throw new Error('no opaque background behind the label');
  const rgb = (): [number, number, number] => pixel().slice(0, 3) as [number, number, number];
  context.clearRect(0, 0, 1, 1);
  layers.forEach(paint);
  const background = rgb();
  const style = getComputedStyle(element);
  paint(style.color);
  const text = rgb();
  context.clearRect(0, 0, 1, 1);
  paint(getComputedStyle(document.documentElement).getPropertyValue('--color-primary').trim() || 'transparent');
  return { text, background, primary: rgb(), fontSizePx: parseFloat(style.fontSize), fontWeight: Number(style.fontWeight) };
}

/** Runs in the page: what still keeps the label from its final look, or '' when nothing does. */
function unsettled(element: Element): string {
  for (let node: Element | null = element; node; node = node.parentElement) {
    const { opacity } = getComputedStyle(node);
    if (Number(opacity) < 1) return `opacity ${opacity} on <${node.localName}>`;
    const moving = node.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity);
    if (moving) return `an animation is running on <${node.localName}>`;
  }
  return '';
}

/**
 * Wait for a panel's opening to end. Playwright counts an element at opacity 0 as visible, and a Vue
 * transition holds its first classes for two frames even with CSS transitions off.
 */
export async function waitUntilSettled(label: Locator, what: string): Promise<void> {
  await expect.poll(() => label.evaluate(unsettled), { message: `${what} stays translucent or animated` }).toBe('');
}

/** Fails unless exactly one visible element with text of its own matches, then measures it. */
export async function measureLabel(label: Locator, theme: string): Promise<Measurement> {
  await expect(label).toHaveCount(1);
  await expect(label).toBeVisible();
  const ownText = await label.evaluate((element) =>
    Array.from(element.childNodes).some((node) => node.nodeType === Node.TEXT_NODE && !!node.textContent?.trim()),
  );
  expect(ownText, 'the measured element holds the label text itself').toBe(true);
  const painted = await label.evaluate(paintedColours);
  return {
    ...painted,
    ratio: contrastRatio(painted.text, painted.background),
    required: requiredRatio(theme, painted.fontSizePx, painted.fontWeight),
  };
}
