<template>
  <div ref="target" class="vnc-screen" data-testid="vnc-screen"></div>
</template>

<script setup lang="ts">
// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * A desktop drawn in the page itself, for an app that reaches it over a websocket of its own origin (#22144).
 *
 * The other way, VncViewer's iframe, loads the client page of the node. That needs a browser that may open the
 * node's address, and the page cannot send a sign-in. Here the app opens the socket, signed in the way all its
 * sockets are, and noVNC's client draws on it. The component connects when it appears and leaves when it goes.
 *
 * The app passes the client (`loadClient`), so only an app that uses this component installs the library.
 */
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { vncClientControls } from '../composables/vncClientControls'
import type { VncToolbarControls } from '../composables/useVncControls'
import type { VncClient, VncClientClass, VncScreenClosed } from '../types'

const props = defineProps<{
  /** Opens the app's signed-in websocket to the desktop. */
  openSocket: () => WebSocket
  /** Loads noVNC's `RFB` class. */
  loadClient: () => Promise<VncClientClass>
  /** What a screenshot says while the desktop has drawn nothing yet, in the app's language. */
  noPictureText: string
}>()

const emit = defineEmits<{
  /** The desktop is on the screen; `controls` act on it (VncToolbar). */
  connected: [controls: VncToolbarControls]
  /** The connection failed or ended, other than by this component going away. */
  closed: [why: VncScreenClosed]
}>()

const target = ref<HTMLElement | null>(null)
let client: VncClient | null = null
let gone = false

function connect(Client: VncClientClass): void {
  const socket = openSocketWithReason()
  try {
    client = new Client(target.value!, socket.channel, { shared: true })
  } catch (error) {
    socket.channel.close()
    throw error
  }
  client.scaleViewport = true
  client.addEventListener('connect', () => { if (!gone) emit('connected', vncClientControls(client!, target.value!, props.noPictureText)) })
  client.addEventListener('disconnect', () => { if (!gone) emit('closed', socket.why()) })
}

/** noVNC tells only that the connection ended; the code and the reason are on the socket's close event. */
function openSocketWithReason(): { channel: WebSocket; why: () => VncScreenClosed } {
  const channel = props.openSocket()
  let why: VncScreenClosed = { code: null, reason: '' }
  channel.addEventListener('close', (event) => { why = { code: event.code, reason: event.reason } })
  return { channel, why: () => why }
}

onMounted(async () => {
  try {
    const Client = await props.loadClient()
    if (!gone) connect(Client)
  } catch (error) {
    if (!gone) emit('closed', { code: null, reason: '', error })
  }
})

onBeforeUnmount(() => {
  gone = true
  client?.disconnect()
  client = null
})
</script>

<style scoped>
.vnc-screen {
  width: 100%;
  height: 100%;
}
</style>
