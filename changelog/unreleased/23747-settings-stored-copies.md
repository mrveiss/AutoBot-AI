---
type: fix
scope: config
issue: 23747
---
Settings that were also written out in dictionaries, attributes and blank-setting fallbacks now follow the configured value: the default LLM provider of each agent (a provider set in the SLM still wins), sampling values, token limits, retries, circuit-breaker thresholds, the log level and the fleet service ports. An agent's health check looks at the provider set for that agent, and reports `unknown` for a provider that has no health checker.
