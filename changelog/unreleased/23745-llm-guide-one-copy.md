---
type: docs
issue: 23745
---
The LLM interface migration guide now exists once, under docs/migration/, and describes the current LLMService and provider registry. Its testing section uses mocks that work with the current interface, and MockLLMInterface gained a chat() method that answers as LLMService.chat() does.
