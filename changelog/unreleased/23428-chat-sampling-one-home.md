---
type: fix
scope: chat
issue: 23428
---
Chat `temperature` and `top_p` now come from one home, `ModelConfig.DEFAULT_TEMPERATURE` / `DEFAULT_TOP_P`: the GUI chat payload, the `LLMService` CHAT task default and `LLMDefaults.DEFAULT_TOP_P` no longer repeat the values as literals.
