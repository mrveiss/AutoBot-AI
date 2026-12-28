---
type: change
scope: pricing
issue: 16326
---
A price override now stores only the rates typed: a cache or audio price left empty follows the price list. Saving an override replaces the earlier one, so a rate typed before and left empty now follows the price list too. An override saved earlier with a cache price of zero keeps that zero until it is saved again. The override form has the audio prices.
