---
type: feat
scope: voice
issue: 23316
---
The TTS worker can now embed an inaudible AudioSeal watermark in every synthesized sample, so generated speech can later be identified as machine-made. An admin switches it on the new TTS Worker page of the SLM settings (save, then apply to the nodes); it is off by default and, when off, the worker's output is unchanged. The AudioSeal weights are fetched at a pinned revision and checked against their sha256 before they load, and a mismatch stops the worker from serving unmarked audio. Each watermarked sentence or stream chunk logs its cost as `watermark_ms=<x> audio_ms=<y> mode=blocking|chunk`.
