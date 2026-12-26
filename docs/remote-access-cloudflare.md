# Use your Reachy Mini from anywhere — with your own relay on Cloudflare

Your robot is at home; you are somewhere else. A **relay** lets Studio (and AI
apps) reach it without opening anything at home to the internet: the robot and
Studio both *connect out* to the relay, and the relay puts them in touch.

This relay runs on **your own Cloudflare account**, on the free plan. Nobody
else runs it, and it is not tied to Hugging Face. It speaks the same protocol
as Hugging Face's relay, so the robot's daemon and the JavaScript SDK use it
unchanged.

What it gives you:

| | |
|---|---|
| Video, voice, moves | live, from anywhere (through Cloudflare's TURN service when a direct connection isn't possible) |
| Robot commands | volume, emotions, status… through the robot's *command link* |
| MCP server | `https://<your relay>/mcp` — AI apps anywhere can control the robot with a token, even with your computer off |

## What it costs

Nothing for one household. Cloudflare's free plan includes 100,000 Worker
requests a day (one robot uses about 12,000), Durable Objects (the relay's
"room") and 1,000 GB of TURN video relay a month (an hour of video is roughly
0.5–1.5 GB). Checked December 2026: see Cloudflare's pricing pages for
current figures.

## What you need

* A Reachy Mini running Studio's private robot software (Settings → Robots → Advanced → *Install
  Studio's private robot software*) — a version with remote access support.
* A free Cloudflare account.
* To be on the same network as the robot for the one-time robot step.

## Set it up from Studio (easiest)

1. **Cloudflare account.** Sign up at <https://dash.cloudflare.com/sign-up>
   (no credit card). Open **Workers & Pages** once: that gives your account
   its `workers.dev` address.
2. **API token.** *My Profile → API Tokens → Create Token → Create Custom
   Token.* Name it "Reachy Mini". Add two permissions, both of type
   **Account**:
   * **Workers Scripts — Edit**
   * **Realtime — Edit** (for the video relay; it may be listed as **Calls**)

   Create it and copy it.
3. **In Studio:** *AI & connections → Use your robots from anywhere → My own relay on
   Cloudflare → Set up my relay on Cloudflare.* Paste the token and press
   **Set up my relay**. Studio creates the relay Worker on your account,
   makes a random **relay key** and an **MCP token**, adds a TURN key, and
   fills in the relay's address. The Cloudflare token is used once and not
   kept. Press **Save**.
4. **On the robot (once, at home):** *Settings → Robots → your robot → Advanced → Set up remote
   access on the robot.* Studio writes the relay settings to the robot over
   SSH and restarts its daemon (a fresh full backup first, roll-back included). The robot
   connects out to your relay and stays connected.
5. **When you're away:** nothing to do. Studio tries the robot on the network
   you're on first, and when it doesn't answer there, reaches it through your
   relay by itself (and back again when you're home). *Robots on my relay*
   lists the robots your relay can see. To have Studio connect only when you
   press Connect, turn on *Disable automatic connections* (AI & connections,
   Connecting to your robots).

The relay runs on Cloudflare, not on your computers, and one relay serves all your
robots and computers.
To use it from another computer, install Studio there, choose *My own relay on
Cloudflare*, and paste the **relay address** and **relay key** (Copy buttons on
the first computer). Don't run *Set up my relay* there: no Cloudflare account or
token is needed on the other computers.

**Updating the relay.** Updating Studio doesn't update the relay. When a new Studio
version brings a newer relay, run *Set up my relay* again on the computer that first
set it up, from anywhere with internet. Once is enough for all your robots and
computers, and it keeps the same relay key and MCP token. (On another computer the
relay would get a new MCP token, and your AI apps would need it.)

## Set it up by hand (wrangler)

For people who prefer the command line. You need Node.js 20+.

```bash
git clone https://github.com/MisterRat/Reachy_Mini_Local_Studio
cd Reachy_Mini_Local_Studio/worker
npm ci
npx wrangler login
npx wrangler deploy                         # prints https://reachy-mini-relay.<you>.workers.dev

# Secrets (each command asks for the value):
npx wrangler secret put RELAY_KEY           # any long random string, e.g. from: openssl rand -base64 32
npx wrangler secret put MCP_TOKEN           # another long random string (for AI apps)
npx wrangler secret put ROBOT_TOKEN         # the robot's access token (Studio: Settings → Robots → Advanced → Access token → Copy)

# Video relay (optional but recommended): Cloudflare dashboard → Realtime → TURN → Create key
npx wrangler secret put TURN_KEY_ID
npx wrangler secret put TURN_KEY_API_TOKEN
```

Then in Studio: *AI & connections → Use your robots from anywhere → My own relay on
Cloudflare*, paste the address and the relay key, **Save**, and continue with
step 4 above.

On the robot without Studio, create `~/.config/reachy_mini/relay.json`
(readable only by the `pollen` user) and restart the daemon:

```json
{"provider": "custom", "url": "https://reachy-mini-relay.<you>.workers.dev",
 "token": "<RELAY_KEY>.robot-1", "command_link": true}
```

```bash
chmod 600 ~/.config/reachy_mini/relay.json
sudo systemctl restart reachy-mini-daemon
```

Every device signs in with `<RELAY_KEY>.<its own name>` (`.robot-1`,
`.laptop`…): the relay keeps one connection per name, so two devices must not
share one.

## MCP from anywhere

AI apps connect to `https://<your relay>/mcp` (Streamable HTTP) with the
header `Authorization: Bearer <MCP token>` (Studio: *AI & connections → MCP on your
relay → Copy*). The tools are the same as Studio's own MCP server, `take_picture`
included once *AI & connections → Let AI apps take pictures* is on in Studio (off by default):
whoever has this token can then see through the robot's camera. Apps that
only accept OAuth sign-in (no way to set a header) can't use the relay's MCP
yet; Studio's own MCP server has OAuth for those. For the
`speak` tool, tick *Let the relay's MCP make the robot speak* when setting up
(or set `TTS_URL`, `TTS_API_KEY`, `TTS_MODEL`, `TTS_VOICE` secrets): the
text-to-speech server must be reachable from the internet. Studio tells the
relay the voice of the personality each robot uses, and the voice speed, whenever
they change; `TTS_VOICE` is used until then.

With several robots, name the one to use (`robot` argument), or set
`DEFAULT_ROBOT`; give each robot's access token in `ROBOT_TOKENS` as JSON
(`{"reachy_mini": "…", "kitchen_bot": "…"}`).

## Security

* Nothing at home accepts connections from the internet.
* The robot checks its **own access token** on every command, itself. The relay
  keeps that token as a secret (`ROBOT_TOKEN`) and adds it to requests that come
  without one, so a Studio with only the relay key can use the robot. That means
  **the relay key is enough to control your robots through the relay**: keep it
  as private as the robot's token. If it ever leaks, delete the Worker in the
  Cloudflare dashboard: that shuts everything out at once.
* Video and audio are end-to-end encrypted by WebRTC: the TURN relay can't see
  or hear them.
* Cloudflare sees commands passing through (e.g. "move head", text to speak)
  and, if you use the relay's MCP, the robot's access token is stored as a
  Worker secret on your account.
* To shut everything out: delete the Worker in the Cloudflare dashboard, or
  set Studio back to *Off* (AI & connections) and run *Set up remote access on the
  robot* again.

## Troubleshooting

| Symptom | Check |
|---|---|
| *Test the relay* fails | the address (it starts with `https://` and ends in `workers.dev`) |
| "refused the relay key" | the key in Studio matches the Worker's `RELAY_KEY` |
| Robot not in *Robots on my relay* | the robot is on and online; run *Set up remote access on the robot* again at home |
| "video only" next to the robot | the robot's command link didn't connect: update the daemon |
| Video never starts on a strict network | the relay needs a TURN key (*Test the relay* says "video relay on") |
