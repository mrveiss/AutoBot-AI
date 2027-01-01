---
type: fix
scope: i18n
issue: 20199
---

Where the main app translated the same English text in ways that differed only in spelling, capitals or a leftover English word (for example "Save" standing in for "Save Changes"), one of the existing translations is now used everywhere. The SLM console takes these translations, so more of it is shown in the chosen language.
