// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** How a tool's price, address and logo are shown (#14847, #14852). */
import type { components } from '@/types/generated/api'

type Price = components['schemas']['ToolPriceBody-Output']
type Translate = (key: string, params?: Record<string, unknown>) => string

export const COST_PERIODS = ['month', 'year', 'seat_month', 'seat_year'] as const
export type CostPeriod = (typeof COST_PERIODS)[number]

export function isPerSeat(period: string): boolean {
  return period === 'seat_month' || period === 'seat_year'
}

/** A recorded price in words. No price is "not recorded", never zero. */
export function priceText(cost: Price | null | undefined, t: Translate): string {
  if (!cost) return t('llc.toolScreens.notRecorded')
  const price = t('llc.toolScreens.price', {
    amount: cost.amount,
    currency: cost.currency,
    period: t(`llc.toolScreens.period.${cost.period}`),
  })
  if (!isPerSeat(cost.period)) return price
  if (cost.seats === null || cost.seats === undefined) return t('llc.toolScreens.priceNoSeats', { price })
  return t('llc.toolScreens.priceSeats', { price, seats: cost.seats })
}

/** An address a browser may follow: http(s) only, so a stored `javascript:` value is never a link. */
export function webAddress(value: string | null | undefined): string | null {
  if (!value) return null
  try {
    const { protocol } = new URL(value)
    return protocol === 'http:' || protocol === 'https:' ? value : null
  } catch {
    return null
  }
}

/**
 * A logo that may be loaded: only one on our own origin. Loading a remote image tells that server who
 * looked and when (owner: no such outside calls).
 */
export function ownOriginImage(value: string | null | undefined): string | null {
  if (!value) return null
  try {
    const address = new URL(value, window.location.origin)
    return address.origin === window.location.origin ? value : null
  } catch {
    return null
  }
}
