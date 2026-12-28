---
type: fix
scope: chat
issue: 23512
---
The chat's web-search fallback no longer hands the model raw page text full of layout whitespace. Result entries (title, URL, snippet) are extracted from the results page, whitespace is collapsed before the length cap (`AUTOBOT_WEB_SEARCH_RESULTS_MAX_CHARS`, default 3000, counts content only), and a page-text fallback is collapsed and flagged as one. The chat shows `command_output` tool messages with collapsed whitespace and puts long output in an expandable section instead of a tall blank bubble.
