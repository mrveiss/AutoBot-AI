---
type: fix
scope: media
issue: 17993
---
An uploaded recording (audio or video container) is refused (415) when its content is no supported container, or is not the type its name says; a chunked transcript upload refused this way is removed from staging and the page names both types. A browser recording that claims no name is judged by its content. A file named `.mp3` may start with junk or padding before its first frames, but an ID3 tag alone is not enough. Recordings already stored are kept, play and transcribe as before; only a knowledge connector's local file whose content is no allowed container is now refused.

A speech model is handed samples only. All audio that is not a PCM WAV read directly is decoded by the same limited ffmpeg process: first audio stream only, its own temporary directory, and limits on CPU time, memory and output that are set before it starts and grow with the input (`AUTOBOT_FFMPEG_CPU_SECONDS_BASE`, `AUTOBOT_FFMPEG_CPU_SECONDS_PER_MB`, `AUTOBOT_FFMPEG_MEMORY_MB`, `AUTOBOT_FFMPEG_OUTPUT_BYTES_BASE`, `AUTOBOT_FFMPEG_OUTPUT_PER_INPUT_BYTE`; 0 turns one off). A PCM WAV with an unusual rate is left to the decoder. There is no limit on total running time, because a recording may be of any length; a decoder that stops making progress is still ended. It has no network where the host lets an unprivileged process drop it (`AUTOBOT_FFMPEG_NETWORK_ISOLATION`). On macOS and Windows these resource limits and the isolation are not applied, which is logged. This is not a file system sandbox. `AUTOBOT_WHISPER_CONTAINER_MIN_BITS_PER_SECOND` is gone: the time budget now follows the decoded length.

When the graphics card fails to load or run speech recognition, the call is retried once on the processor, and the card is tried again after a cool-down (`AUTOBOT_WHISPER_GPU_COOL_DOWN_SECONDS`, 300 seconds by default). The multimodal status lists the device of each loaded speech model.
