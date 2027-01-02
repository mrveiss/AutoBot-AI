---
type: refactor
scope: llm
issue: 18560
---
The page that proposes regions for data extraction asks the configured language model through the same service as chat, and says so clearly when no usable answer is available or the model cannot read images. An image goes only to a provider chosen for images; where that is not so, the chat says it. Calls to Amazon Bedrock run beside other requests.
