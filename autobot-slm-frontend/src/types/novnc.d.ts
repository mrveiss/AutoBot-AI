// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// @novnc/novnc ships no types. `@autobot/vnc` names the part of its client that AutoBot uses.
declare module '@novnc/novnc' {
  const RFB: import('@autobot/vnc').VncClientClass
  export default RFB
}
