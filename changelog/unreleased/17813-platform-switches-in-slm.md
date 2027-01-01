---
type: feat
scope: slm
issue: 17813
---
Feature flags (access control enforcement), the background scheduler switches and the Telegram bot settings moved from the main app's preferences to the SLM, under Settings > Feature Flags, Schedulers and Telegram. The preferences keep every section of one person. Along the way: a failed scheduler change stays on screen instead of being cleared by the reload; violation figures or a Telegram state that cannot be read are shown as an error, not as empty or "not configured".
