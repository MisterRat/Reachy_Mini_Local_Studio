# Reachy Mini Local Studio

Talk to your Reachy Mini with a language model you host yourself, from a web
page, with **no cloud, no accounts and no telemetry**.

- Live camera view, chat, and push-to-talk through the **robot's own microphone**
- Replies are spoken through the **robot's speaker**
- The model controls the robot with tools: move head, antennas and body, take a
  picture with the camera and look at it, wake up / sleep, play recorded emotions
- Works with any **OpenAI-compatible** server: Open WebUI, Ollama, vLLM,
  llama.cpp, LocalAI, speaches, Kokoro-FastAPI …
- Token sign-in; API keys stay on the server
- One Docker container, built and published by GitHub Actions

It uses the local mode of the JavaScript SDK from the
[MisterRat/reachy_mini](https://github.com/MisterRat/reachy_mini) fork: the
browser connects **directly to the robot** over WebRTC on your network
(`ws://<robot>:8443`), without Hugging Face's relay.

```
 browser ──WebRTC (camera, mic, speaker, motion)──► robot / simulator :8443
    │
    └──► Studio container :8080 ──► LLM / speech-to-text / text-to-speech (OpenAI-compatible)
                                 └─► robot REST API :8000 (emotion list)
```

## Run it (Portainer or docker compose)

Image: `ghcr.io/misterrat/reachy_mini_local_studio:latest`. Deploy `docker-compose.yml`
as a stack and set:

| variable | example | meaning |
|---|---|---|
| `APP_TOKEN` | *(secret)* | password for the web page — set it |
| `ROBOT_HOST` | `192.168.1.50` | robot or simulator address. Your **browser** connects to it directly, so use an address the browser can reach |
| `ROBOT_TOKEN` | *(secret)* | the robot's access token, if it requires one (the daemon swap tool shows it) |
| `LLM_BASE_URL` | see below | OpenAI-compatible base URL |
| `LLM_API_KEY` | *(secret)* | key for that server (if it needs one) |
| `LLM_MODEL` | `qwen2.5-vl:7b` | default model (users can pick another in the page) |
| `STT_BASE_URL`, `STT_API_KEY`, `STT_MODEL` | | speech-to-text; empty = same server as the LLM. Default model `whisper-1` |
| `TTS_BASE_URL`, `TTS_API_KEY`, `TTS_MODEL`, `TTS_VOICE` | | text-to-speech; empty = same server as the LLM. Defaults `tts-1` / `alloy` |
| `STUDIO_PORT` | `8080` | port published on the host |

Optional: `SYSTEM_PROMPT` (default personality), `STT_ENABLED=false`,
`TTS_ENABLED=false`, `TTS_FORMAT` (default `mp3`), `REQUEST_TIMEOUT` (seconds,
default 120), `ROBOT_API_PORT` (8000), `ROBOT_SIGNALING_PORT` (8443).

### Base URLs for common servers

| server | `LLM_BASE_URL` | speech |
|---|---|---|
| Open WebUI | `http://<host>:3000/api` (API key from Settings → Account) | `STT_BASE_URL` / `TTS_BASE_URL` = `http://<host>:3000/api/v1` |
| Ollama | `http://<host>:11434/v1` | needs a separate speech server |
| vLLM / llama.cpp server / LocalAI | `http://<host>:<port>/v1` | LocalAI serves speech too |
| speaches (Whisper + Kokoro/Piper) | — | `http://<host>:8000/v1` |
| Kokoro-FastAPI | — | `TTS_BASE_URL=http://<host>:8880/v1`, `TTS_MODEL=kokoro`, `TTS_VOICE=af_heart` |

Pick a model that supports **tool calling**; for the camera, one that also
accepts **images** (for example Qwen2.5-VL, Llama 3.2 Vision, Gemma 3).

## Using it

Open `http://<docker-host>:8080`, enter the token, and the page connects to the
robot. Type, or hold **Hold to talk** (or the space bar) and speak to the robot.
*Send camera with each message* lets the model always see the room; otherwise it
takes a picture when it decides to (`look`). *Settings* edits the personality.

Recorded emotions are offered to the model when the robot has the
`pollen-robotics/reachy-mini-emotions-library` dataset cached (Reachy Mini
Wireless ships with it).

## Robot side

Use a daemon from the fork with offline mode (the default there), or any recent
upstream daemon: the local WebRTC signalling server on port 8443 is built in.
No Hugging Face token is needed on the robot.

To switch a Reachy Mini Wireless to the fork (and back), use
[`tools/daemon-swap`](tools/daemon-swap/README.md): a Windows exe that backs up the
robot's daemon, installs the other one, verifies it, and rolls back automatically if
anything fails.

## Development

```bash
# next to a checkout of the fork:  ../reachy_mini
(cd ../reachy_mini/ts && npm ci)
(cd web && npm ci && npm run build)          # -> web/dist
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q                           # server tests against fake services
python tests/fake_services.py &               # fake OpenAI-compatible server on :9100
APP_TOKEN=dev LLM_BASE_URL=http://127.0.0.1:9100/v1 ROBOT_HOST=<robot> .venv/bin/python -m server.app
```

| path | what |
|---|---|
| `server/app.py` | FastAPI backend: auth, LLM/speech relay, robot REST relay, serves the UI |
| `web/src/main.ts` | page wiring |
| `web/src/agent.ts` | conversation loop with tool calls |
| `web/src/tools.ts` | robot tools the model can call |
| `web/src/voice.ts` | robot mic → speech-to-text, text-to-speech → robot speaker |

## License

Apache-2.0
