---
type: chore
scope: tests
issue: 14006
---
Tests of the SLM's update API can check what an answer contains: the stand-ins for the response models now have the real field names. Two test files that passed only after others had run now load what they need themselves (#18187).
