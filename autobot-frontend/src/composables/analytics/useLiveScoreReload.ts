// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The live connection sends only the score (#24014). When its overall score or grade is not the loaded one, what
 * goes with the score is read again: once for each change, so that a read that disagrees with the live score
 * does not start another.
 */
import type { QualityHealthScore } from './qualityReaders'

type Score = Pick<QualityHealthScore, 'overall' | 'grade'>

export function useLiveScoreReload(reload: () => Promise<unknown>) {
  let loaded = ''
  let asked = ''
  const key = (score: Score) => `${score.overall}|${score.grade}`
  const noteLoaded = (score: Score): void => {
    loaded = key(score)
  }
  const checkLive = (score: Score): void => {
    const live = key(score)
    if (!loaded || live === loaded) {
      asked = ''
    } else if (live !== asked) {
      asked = live
      void reload()
    }
  }
  return { noteLoaded, checkLive }
}
