---
type: fix
scope: slm
issue: 17486
---

The generated non-English files of the SLM console no longer hold the English text for a string that has no translation: the key is left out, and the console shows the English text as before. The untranslated strings can now be counted per language, and a check fails when a string that was translated would show English. The locale check no longer describes key presence as completeness.
