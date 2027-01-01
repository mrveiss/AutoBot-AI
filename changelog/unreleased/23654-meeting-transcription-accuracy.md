---
type: feat
scope: voice
issue: 23654
---
`python -m eval.speech.meetings` measures the transcriber on a set of meetings kept on the host: word and speaker-separation error rates, numbers only, with no external provider. A recording is used only when the set records the right to use it. A run that another recogniser or model served in part is reported as incomplete.
