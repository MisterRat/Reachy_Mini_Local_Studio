# Reachy Mini Local Studio

One desktop app for your Reachy Mini, with **no cloud, no accounts and no telemetry**.
Windows and Linux, built from one code base by GitHub Actions (macOS builds are paused for now).

- **Setup wizard**: finds your robot on the network, connects to it and makes its first
  backup. Keeps a list if you have several
- **Reachy tab**: camera (off until you turn it on), live 3D view, status, expressions
  and dances, move Reachy by hand, sound, and a chat
- **Quick settings**: the everyday switches (volume, microphone, personality, privacy,
  updates…); everything else is under **Settings**: Robots, Conversation app, Media,
  AI & connections, Privacy & logs
- **Chat with the robot** through any OpenAI-compatible AI you host (Open WebUI,
  Ollama, LM Studio, vLLM, llama.cpp…). Hold to talk through the robot's microphone;
  replies come out of its speaker. The AI moves the head, antennas and body,
  looks through the camera and plays emotions.
- **Reachy talks on its own**, with this computer off: Studio installs and sets up the
  local-first conversation app on the robot (personalities, voice, answer only to its
  name, recognising people)
- **Privacy & logs**: logs are kept 24 hours, then deleted; see everything Studio and the
  robot keep, and delete it
- **Swaps the robot's software** between Pollen's daemon and the local-first fork
  ([MisterRat/reachy_mini](https://github.com/MisterRat/reachy_mini)), with a
  backup first and automatic rollback
- **Full backups on this computer**: a complete, verified copy of the robot (software,
  settings, files, Wi-Fi networks). Nothing that changes the robot runs until one
  exists, and every software change makes a fresh one first. One-button restore.
- **Access tokens**: creates the robot's token, lets you copy it or make a new one
- **MCP server** so other AI apps can control the robot (standard Model Context Protocol)
- **Use your robots from anywhere** (optional): through your own relay on Cloudflare's
  free plan, set up from Studio in one step, or through Hugging Face. Nothing at home
  is opened to the internet. The relay also has its own MCP server, always on.
- Optional: stays in the tray, starts with the computer, checks GitHub for updates,
  lets your phone open Studio. Every option is off until you turn it on.

## Install

Download the file for your computer from the
[latest release](https://github.com/MisterRat/Reachy_Mini_Local_Studio/releases/latest):

| | file | first start |
|---|---|---|
| Windows 10/11 | `ReachyMiniLocalStudio-windows-x64.exe` | SmartScreen may warn about an unknown app: *More info → Run anyway* |
| macOS (Apple silicon) | paused: the last Mac app is in v0.2.4 (`ReachyMiniLocalStudio-macos-arm64.zip`) | unzip, then right-click the app → *Open* (it isn't signed by Apple) |
| Linux x64 | `ReachyMiniLocalStudio-linux-x64.tar.gz` | `tar xzf …` then `./reachy-mini-local-studio`; opens in your browser |

To update, quit Studio first (it may still be running in the tray: right-click its icon →
*Quit*), then start the new file. While an older one is running, opening the new one only
brings the older one to the front. On Windows, the file's *Properties → Details* shows its version.

Studio looks for new versions only if you turn that on (**Quick settings → Check for new
versions**). Betas are listed on the [releases page](https://github.com/MisterRat/Reachy_Mini_Local_Studio/releases);
Studio tells you about them only with *Also tell me about beta versions* on.

Nothing is installed system-wide. Settings live in `%APPDATA%\ReachyMiniLocalStudio`
(Windows), `~/Library/Application Support/ReachyMiniLocalStudio` (macOS) or
`~/.config/reachy-mini-local-studio` (Linux). Keys and tokens go in the system
keychain (Windows Credential Manager, macOS Keychain, Secret Service) when there is one.

## Using it

1. The **setup wizard** opens the first time: it finds your robot, connects to it and
   backs it up (see [Setup wizard](#setup-wizard)). Add another robot later with
   **Robots → Set up a robot**.
2. **AI & connections → AI model**: the address of your AI server and a model. Pick a model
   that supports **tool calling**; for the camera, one that also takes **images**
   (Qwen2.5-VL, Llama 3.2 Vision, Gemma 3…). It is used when you type and when Reachy talks
   on its own with the built-in voice.
3. **Reachy** tab: type, or hold **Hold to talk** (or the space bar).

**A model that can't see pictures** still works. When the AI server refuses a picture, Studio asks
again without it, remembers that model and sends it no more pictures; each new chat with it says
so. *Try pictures again* under the AI model forgets that. On the robot, the conversation app does
the same until it restarts.

**Global System Prompt** (AI & connections): instructions for every personality, in the typed chat
and when Reachy talks on its own. They go before the personality's own.

| AI server | Server URL | voice |
|---|---|---|
| Open WebUI | `http://<host>:3000/api` (key: Settings → Account) | voice URLs `http://<host>:3000/api/v1` |
| Ollama | `http://<host>:11434/v1` | needs a separate speech server |
| LM Studio | `http://<host>:1234/v1` | needs a separate speech server |
| vLLM / llama.cpp / LocalAI | `http://<host>:<port>/v1` | LocalAI does speech too |
| speaches (Whisper + Kokoro/Piper) | — | `http://<host>:8000/v1` |
| Kokoro-FastAPI | — | speech URL `http://<host>:8880/v1`, model `kokoro`, voice `af_heart` |

## Conversation on the robot

**Settings → Conversation app** sets up Reachy to talk by itself, with this computer off: the
[local-first conversation app](https://github.com/MisterRat/reachy_mini_conversation_app)
(our fork of Pollen's, nothing reaches the internet unless you turn it on) runs on the robot.

- **Install our conversation app**: Studio downloads the release's wheel from GitHub on this
  computer, checks GitHub's SHA-256, backs up the conversation app and its settings, then
  installs it in place of Pollen's copy. Personalities, the people Reachy knows and settings are
  kept. *Undo the last update* puts the one from before back. The version is pinned in
  `reachy_studio/conversation_version.py`.
- **Reachy's voice**: *Built in* uses your own AI model and voice servers (*AI & connections*):
  speech recognition, the AI model and speech, all OpenAI-compatible. Or *My own
  speech-to-speech server* (`ws://<host>:<port>/v1/realtime`).
- **Settings** saved on the robot: time zone, answer only when it hears its name (follow-up
  window, which "That's all" or "Never mind" ends early; both antennas move the moment it hears its name, recognised on the robot itself, for any
  name), local web search (SearXNG) and weather.
- **Timers, alarms, reminders and lists**: ask Reachy ("Ten minutes for the pasta", "Add milk to the
  shopping list"), or use the card on the Reachy tab (Quick settings → Look → *Show timers and
  lists*). The robot keeps them and rings by itself, with Studio closed and the AI server off;
  push an antenna to stop it. Needs our robot software. Not for medicine or safety.
- **Speaking first**: Reachy may greet people it knows; switch it off in Quick settings, or set quiet
  hours. Timers, alarms and reminders are always said.
- **Messages for people**: "When you see Sam, tell him the parcel came." Reachy says it the next time it
  recognises Sam. Needs *Recognise people*.
- **Books read aloud**: add an ePub, PDF or text file, or a book from your Calibre library, under Settings → Media.
  "Read me my book" reads it word for word and keeps your place. Needs the built-in voice.
- **Cooking, games and language practice**: "Help me cook pancakes", "Quiz me about space". Off until you turn
  it on in Settings → Conversation app.
- **Good-morning briefing, calendar, news, follow-ups**: each off until you turn it on in Settings →
  Conversation app. The calendar is read-only, from its secret iCal link, and only for people you mark as
  household; Reachy keeps no events.
- **Privacy Mode**: a button in Quick settings. Reachy goes to sleep and the conversation app stops, so nothing
  on it listens or looks until you wake it. Or ask Reachy to stop listening for a while: microphone and camera
  off in the conversation app until the time is up or an antenna is pushed.
- **Weather**: choose a country, type a postal code or a town and press *Find*; pick Celsius or
  Fahrenheit, and whether Reachy may look up other places too. From Open-Meteo (free, no account;
  place data from GeoNames). It doesn't know the postal codes of every country: type the town then.
  Coordinates and your own Open-Meteo server are under *Advanced*.
- **Personalities**: kept in Studio's settings file and shared by all your robots (each robot
  keeps a copy, brought in line whenever Studio connects). Pick the one Reachy uses in Quick
  settings. Each has a voice, a greeting, instructions and **Also answers to**: other ways speech
  recognition writes the name (for example "Zoe" for "Zoey"). Under it, the sentences Reachy
  didn't answer because it didn't hear its name, with a button to add a spelling that sounds like
  the name.
  Quick settings shows them as pictures; your own can have any picture you choose.
- **Language and behaviour**: language, gestures while talking, head and antenna moves, and
  whether it may look through its camera.
- **People Reachy knows** (off by default): Reachy greets someone new, learns their name and a few
  things about them, and knows them next time. It keeps faceprints (numbers worked out from a
  face), never pictures, on the robot only. While Studio runs, it does the face work on this
  computer, so the robot only takes a photo every 3 seconds.
- **Start talking / Stop**, and **start when an antenna is pushed**: about 10 degrees to the side,
  held for a moment. A light tap isn't enough.
- **Go back to Pollen's conversation app** (from the robot's factory copy).

## Privacy & logs

Logs (the robot's software, the conversation app, Studio and its robot jobs) are kept 24 hours,
for finding problems, then deleted. What Reachy learns about people is kept in *People Reachy knows*,
which you manage person by person. Lists, repeating alarms and the books you add stay until you delete
them. The tab lists everything Studio and the robot keep, what it
is, and a button to delete it.

## Setup wizard

The first time Studio opens, a three-step wizard walks you through it:

1. **Find your robot:** Studio searches your network and shows what it finds; if your
   robot isn't listed, type its address. A robot that isn't on your Wi-Fi has its own
   hotspot on: Studio notices it and helps you [put it on your Wi-Fi](#wi-fi).
2. **Connect:** Studio checks it can reach the robot, signs in (Pollen's defaults are
   tried first; it asks for the password only if you changed it) and reads its token.
3. **Back up:** choose where backups go (a backup drive or NAS folder is fine), then
   Studio checks the robot and this computer are ready and makes the first verified
   backup, with progress for packing, copying and checking.

The simulator and a Reachy Mini Lite skip the backup (nothing to back up). Run it again
any time: *Set up a robot* on the Robots tab, or AI & connections → *Run the setup wizard again*.
Nothing you've set up is lost.

## Sign-in to the robot

Every Reachy Mini Wireless leaves the factory with the same SSH user and password (`pollen` /
`root`), so anyone on your network can sign in to it. Under **Robots → Sign-in to the robot**:

- **Change the robot's password**: type one or press *Suggest one*, and write it down. Studio sets
  it over SSH, signs in with it to be sure (or puts the old one back), and keeps it in this
  computer's credential store, never in the settings file or a log. On another computer, type it
  once; Studio saves it when it has worked. Needs a verified backup first, like every change.
- **The robot's identity**: Studio remembers the robot's SSH key the first time it signs in. If
  another machine answers at the robot's address, Studio stops before sending the password. After
  resetting, reflashing or replacing a robot, press *Trust this robot again*.

## Backups on this computer

On the **Robots** tab, *Backups on this computer* makes a complete copy of a Reachy Mini
Wireless over SSH and keeps it in the folder you chose (default: `backups` in Studio's
settings folder), as `<robot>/<date>/`:

- **What's in it:** `/venvs` (the daemon and the apps), the robot user's home folder
  (settings, access token, relay settings, the conversation app's memory and
  personalities; caches left out), the saved Wi-Fi networks with their passwords,
  the robot's name and hosts file, its system services and sudo rules, Pollen's
  Bluetooth setup scripts and the boot settings. On a stock robot: about 26,000 items,
  625 MB, packed to about 200 MB.
- **How it's checked:** `tar` packs it on the robot as root (through `sudo`, with the
  SSH password) and `sha256sum` fingerprints the file; the copy on this computer must
  have the same fingerprint; then it is read back completely and every file is listed
  with its SHA-256 (`files.json.gz`). `manifest.json` records the robot, its software
  and `"verified": true`. Only verified backups count.
- **The rule:** nothing that changes the robot (installing or removing software,
  tokens, remote access, idle behaviours, deleting daemon copies) is allowed until a
  verified backup of it is on this computer. *Check what's installed* makes the first
  one by itself. Every software change makes a fresh backup first.
- **Restore** puts every file back. The software environments are swapped whole (no
  leftover files); if unpacking fails, the previous ones are put back. A fresh backup
  of the robot as it is now is made first. A changed robot name or boot setting takes
  effect at the robot's next restart.
- **How many are kept:** the most recent backup of each day there was a change, five in all
  (the same for the conversation app's own backups). A backup identical to the one before it
  replaces it. *Delete this backup* removes one by hand.

## Wi-Fi

**Robots → Wi-Fi** shows the robot's network, signal, channel and band, and:

- **Wi-Fi power saving**: one switch showing what the Wi-Fi driver actually applied. Off is
  recommended (lag, dropped video, stalled backups otherwise). The robot reconnects to apply it.
  The one change allowed before a backup exists.
- **Change Wi-Fi network**: *Look for networks* lists what the robot sees (strongest first, one
  line per name and band). Pick one, type its password, *Move the robot to this network*. The
  change runs on the robot by itself (the robot drops off for up to a minute); if the new network
  doesn't connect or its router doesn't answer, the robot goes back to its current network, which
  stays saved as a fallback. Studio then finds the robot again (same machine id; by its old
  address or its `.local` name) and updates its address. The password goes straight to the robot
  over SSH and isn't kept by Studio or written to any log.
- **On its own hotspot**: a robot that can't get on its Wi-Fi turns on the network
  `reachy-mini-ap` (password `reachy-mini`, the same on every Reachy Mini). When Studio looks for
  robots, or can't reach yours, it checks whether that hotspot is in range. Connect this computer
  to it and the setup wizard finds the robot there, backs it up if it has no backup yet, and moves
  it to your Wi-Fi. If Windows doesn't let apps see Wi-Fi networks (*Settings, Privacy & security,
  Location*), Studio can't tell whether the hotspot is in range; everything else works the same.
  Change the robot's password (*Robots → Sign-in to the robot*): anyone near can join the hotspot.

## Robot software (daemon swap)

On the **Robots** tab, under *Advanced*, *Robot software*, Studio signs in to a Reachy Mini Wireless
over SSH (see [Sign-in to the robot](#sign-in-to-the-robot)) and can:

- **Install Studio's private robot software**: the fork, with offline mode on and an
  **access token** that other devices need. Apps running on the robot itself don't.
  It installs the fork release this Studio was built and tested with
  (`reachy_studio/fork_version.py`, e.g. `v1.16.0-local` = Pollen's v1.16.0 plus the
  fork's changes). The *Follow the fork* workflow opens a pull request when the fork
  publishes a newer one.
- **New access token** without changing anything else (the old one stops working)
- **Go back to Pollen's robot software**, **Go back to this version** for an older one kept on the robot,
  **Delete the older versions**. The robot keeps the two before the current one (about 450 MB
  each); older ones are deleted after a change, and the full backups stay on this computer

None of these run until a verified full backup of the robot is on this computer
(see [Backups on this computer](#backups-on-this-computer)). Every change then: makes a
**fresh full backup** to this computer, checks it's a Reachy Mini and has space and
internet, keeps a quick copy of `/venvs/mini_daemon` in `~/daemon-swap/` on the robot,
installs the same way the robot's updater does, restarts, **verifies** (for the fork:
requests without the token are refused), and **puts the quick copy back by itself** if
anything fails. Pollen's factory copies in `/restore` are never touched. With the fork installed, the robot's own
*Update* button is blocked (it would silently put Pollen's daemon back): switch with
Studio instead. The token is written over SFTP to `~/.config/reachy_mini/access_token`,
never on a command line or in a log.

Command line (same code): `python -m reachy_studio.daemon_swap --help`.

## Use your robots from anywhere

![How Studio, AI apps and the robot connect: on your home network, through your own Cloudflare relay, or through Hugging Face's relay](docs/connectivity.svg)

Off by default: then nothing goes to the internet. **AI & connections → Use your robots from
anywhere** offers:

- **My own relay on Cloudflare**: a small relay (the `worker/` folder) that Studio
  puts on *your* Cloudflare account, on the free plan. Video, voice, moves, robot
  commands, and an MCP server at `https://<your relay>/mcp`. Guide:
  [docs/remote-access-cloudflare.md](docs/remote-access-cloudflare.md).
- **Hugging Face**: Pollen's relay, with a Hugging Face account. Video, voice and moves.
  Guide: [docs/remote-access-huggingface.md](docs/remote-access-huggingface.md).

Both use the same protocol, so the robot's daemon and the browser SDK work with
either. The robot and Studio only make outgoing connections, and the robot's
access token is still required for every command.

**Home or away, by itself.** Studio tries a robot on the network you're on first; if it
doesn't answer, it tries your relay (when one is set up), otherwise it searches your network
once. It checks only when something changes (Studio starts, the network changes, the computer
wakes, a request fails), never on a timer. *Disable automatic connections* (AI & connections,
Connecting to your robots) stops all automatic connecting and searching.

Through the relay, whatever needs SSH is greyed out with the reason next to it: installing and
updating, backups, Wi-Fi, books and most settings of the conversation app. Studio still shows
which versions the robot has, so you know an update is waiting for you at home.

The Cloudflare relay is set up **once**, with a Cloudflare API token, on one computer. Every
other Studio just needs the relay address and relay key.

## Studio's MCP server

**AI & connections → Studio's MCP server** turns it on (port 8346 by default). Studio shows the address,
for example `http://192.168.1.20:8346/mcp` (transport: Streamable HTTP).

**Sign-in: the MCP access token.** AI apps send it as `Authorization: Bearer <token>`.
Copy it from AI & connections and paste it where the app asks for an API key or headers. This
works on your network and over the internet. *New token* replaces it.

Tools: `list_robots`, `robot_status`, `get_pose`, `wake_up`, `go_to_sleep`,
`move_head`, `move_antennas`, `turn_body`, `list_emotions`, `play_emotion`,
`stop_moves`, `get_volume`, `set_volume`, `speak`, `take_picture`. Each takes an optional `robot`
(its name, from `list_robots`) when you have several. The AI app never needs a robot's
address: Studio reaches the robot, at home or through your relay.

`speak` uses the voice of the personality the robot uses (the general voice when it has none of its
own) and Studio's voice speed.

`take_picture` sends one photo from the robot's camera to the AI app that asked, so its AI
model must accept **images** as well as tool calling (in Open WebUI: the model's *Vision*
capability on, and *Function Calling* on *Native*). Neither Studio nor the robot keeps the
photo; the AI app may keep it in its chat history. **AI & connections → Let
AI apps take pictures** must be on (it is off by default); then anyone with the MCP access
token can take pictures. The robot enforces the switch, so it covers the relay's MCP server too.

### From the internet (optional)

Getting traffic from the internet to Studio is up to you: a tunnel
(Cloudflare Tunnel, Tailscale Funnel, ngrok…), a reverse proxy, or your own domain
with a port forward. Those usually provide HTTPS. If you'd rather have Studio
serve HTTPS itself, give it your certificate and key (PEM files) under
*HTTPS and OAuth*.

**OAuth** (off by default) is only for AI apps that can't send a token and only take
a URL (some hosted assistants' "custom connector"). Tick *Also allow OAuth sign-in*
and enter the public `https://` address. Those apps then open a Studio page asking
for the MCP access token once, and stay signed in. The bearer token keeps
working either way. Studio implements the MCP authorization spec: protected resource
metadata (RFC 9728), authorization server metadata (RFC 8414), dynamic client
registration (RFC 7591), PKCE, refresh-token rotation. *New token* or *Sign out all AI
apps* signs them all out.

## Open Studio from other devices

**AI & connections → Open Studio from other devices** lets a phone or another computer open
Studio at `http://<this-computer>:8765/`, signed in with the Studio token shown there. Off by
default: then only this computer can open it.

## Development

```bash
# with the fork checked out next to this repo: ../reachy_mini
(cd ../reachy_mini/ts && npm ci)
(cd web && npm ci && npm run build)           # -> web/dist
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q                            # against fake robot / AI services
.venv/bin/python -m reachy_studio --browser    # run it
python tests/fake_services.py                  # fake OpenAI-compatible server on :9100
```

The released builds use the exact versions in `requirements.lock`. Its first lines hold the command that
renews it: run that now and then, and after changing `requirements*.txt`.

Build a package for the current OS:
`python packaging/make_icons.py && pyinstaller packaging/studio.spec`.
`--self-test` starts the servers, makes a real MCP call and exits (CI runs it on each OS).

**Releases are automatic.** Every merge to `main` is built and tested on Windows and Linux;
when both pass, GitHub publishes the next release with the apps attached. macOS builds are
paused (GitHub's Mac machines kept delaying releases); the code still supports the Mac, so
adding the macOS line back to the build matrix in `.github/workflows/build.yml` brings them
back. A merge
is released as a **beta** of the next version (`1.3.0-beta.1`, `1.3.0-beta.2`, …), which GitHub
marks as a pre-release. To publish a finished version, which becomes *Latest*, raise the version in
`reachy_studio/__init__.py` to it (e.g. `1.3.0`, or `1.2.1` for an urgent fix) and merge. A commit with `[skip ci]` in its message is neither built nor released.

| path | what |
|---|---|
| `reachy_studio/desktop.py` | window, tray, single instance, starts the servers |
| `reachy_studio/server.py` | the app's local API and the web UI |
| `reachy_studio/mcp_server.py`, `mcp_auth.py` | MCP server, bearer and OAuth sign-in |
| `reachy_studio/daemon_swap.py` | SSH daemon swap with backup and rollback |
| `reachy_studio/robot_backup.py` | full backups to this computer: make, verify, restore |
| `reachy_studio/backup_keep.py` | how many backups are kept |
| `reachy_studio/robot_api.py` | reaching each robot: directly, or through the relay when away |
| `reachy_studio/robot_conversation.py` | installs and sets up the conversation app, personalities |
| `reachy_studio/robot_faces.py`, `face_engine.py` | face recognition done on this computer |
| `reachy_studio/privacy.py` | what is kept, logs kept 24 hours |
| `reachy_studio/discovery.py` | mDNS + subnet scan |
| `reachy_studio/cloudflare.py` | sets up your relay Worker on Cloudflare |
| `worker/` | the relay: Hugging Face-compatible signalling, TURN, robot command link, MCP (TypeScript, `npm test`) |
| `web/src/` | UI: `main.ts` Reachy tab and chat, `wizard.ts` setup wizard, `robots.ts`, `settings.ts`, `conversation.ts` and `convlive.ts` conversation app, `books.ts`, `agenda.ts` timers and lists, `agent.ts`, `tools.ts`, `voice.ts` |
| `packaging/` | PyInstaller spec, icons, and the version and copyright Windows shows for the file |
| `.github/scripts/next_version.py` | which version a merge to `main` is released as |
| `tests/fake_robot/setup_fake_robot.sh` | fake robot over SSH for testing the daemon swap |

## License

Apache-2.0. See `NOTICE`.
