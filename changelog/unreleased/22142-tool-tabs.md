---
type: fix
scope: backend
issue: 22142
---
The tool tabs no longer reach for AutoBot's own machine or a literal home directory. The chat Desktop context panel and the session save now take the selected /secrets host and read its screen size over that host's VNC endpoint (the local-display system, window and process reads are gone; #22145). The SLM file browser's roots come from `GET /files/roots`, which derives them from the SSOT install base, logs directory and system config directory (`AUTOBOT_SYSTEM_CONFIG_DIR`) (#22149). SLM tool tab names and node-service errors, the chat SSH terminal's connection error, and the chat browser panel's start page and viewport are translated or env-backed instead of literal (#22149, #22150). #22142 itself, #22141, #22144 and #22146 were already landed on main apart from host evidence.
