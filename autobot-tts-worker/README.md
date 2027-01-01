# AutoBot TTS Worker

Text-to-speech microservice using [Pocket TTS](https://huggingface.co/kyutai/pocket-tts)
(400M params, Apache 2.0). Runs natively on the NPU VM (172.16.168.22) via systemd.

## Architecture

```
autobot-backend POST /api/voice/synthesize
    └─► TTS Worker POST /tts/synthesize (NPU node, port 8083)
            └─► Kani-TTS-2 (CPU mode, ~3GB RAM)
```

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | /health | Service health + model status |
| POST | /tts/synthesize | Text → WAV audio (form: `text`) |
| POST | /tts/clone-voice | Zero-shot voice cloning (form: `text` + `reference_audio` file) |

## Deployment

Managed by Ansible role `tts-worker`. Deploy via:

```bash
cd autobot-slm-backend/ansible
ansible-playbook playbooks/deploy-full.yml --tags tts-worker
```

## Configuration (environment variables)

| Variable | Default | Description |
|----------|---------|-------------|
| `TTS_HOST` | `0.0.0.0` | Bind address |
| `TTS_PORT` | `8083` | Listen port, rendered from `tts_port` in the tts-worker role, which is authoritative. 8082 is WSL2/Hyper-V reserved on the NPU host class (#3431, incident #3464). |
| `TTS_GPU_MIN_FREE_MB` | `2048` | Free memory on the NVIDIA card needed before the model is loaded onto it; with less, or when the card fails, the worker runs on the processor (#13766). `/health` names the device |
| `TTS_GPU_RETRY_SECONDS` | `300` | Seconds after leaving the card before it is tried again; 0 waits for a restart |
| `TTS_FORCE_CPU` | `false` | `true` keeps the model off the card even with a CUDA build of torch; the role sets it when `tts_has_gpu` is false |
| `TTS_RATE_MIN` | `0.5` | Slowest speaking rate a request may ask for, as a factor of the voice's own speed (#23136). A value outside 0.5 to 2.0 is cut to it |
| `TTS_RATE_MAX` | `2.0` | Fastest speaking rate a request may ask for; a rate outside the two is refused with `voice.rate_out_of_range` |
| `TTS_WARM_VOICES` | `4` | Lately used voices, besides the default one, warmed again after a restart (#21365); 0 remembers none. The list (`recent-voices.json` in the voices directory) holds voice ids and times only |
| `TTS_WARM_VOICES_MAX_AGE_DAYS` | `30` | Days without use after which a voice leaves that list |
| `TTS_MODELS_DIR` | `/var/lib/autobot/models/tts` | Model cache directory |
| `HF_TOKEN` | *(unset)* | HuggingFace auth token — needed for the gated voice-cloning weights. Set via `vault_hf_token` in Ansible vault. |

## Resource Requirements

- RAM: ~3 GB (CPU inference)
- Disk: ~3 GB (model weights cached on first startup)
- CPU: multi-core recommended (inference is CPU-bound)

## Issue

Implements GitHub issue #928 (Phase 19: Voice & Audio).
