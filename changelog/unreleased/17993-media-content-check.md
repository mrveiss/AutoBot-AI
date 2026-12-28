---
type: fix
scope: media
issue: 17993
---
An audio or video upload is refused (415) when its content is not what its name says, or is no supported container, and the decoder picks its reader from the content. Recordings already stored play and transcribe as before. Every file is now read by a limited ffmpeg process: first audio stream only, its own temporary directory, limits on CPU time, memory and output that grow with the input (`AUTOBOT_FFMPEG_CPU_SECONDS_BASE`, `AUTOBOT_FFMPEG_CPU_SECONDS_PER_MB`, `AUTOBOT_FFMPEG_MEMORY_MB`, `AUTOBOT_FFMPEG_OUTPUT_BYTES_BASE`, `AUTOBOT_FFMPEG_OUTPUT_PER_INPUT_BYTE`; 0 turns one off), and no network where the host lets an unprivileged process drop it (`AUTOBOT_FFMPEG_NETWORK_ISOLATION`). This is not a file system sandbox. When the graphics card fails to load or run speech recognition, it is retried once on the processor and stays there until restart.
