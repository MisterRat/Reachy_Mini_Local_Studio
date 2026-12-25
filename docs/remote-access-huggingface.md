# Use your Reachy Mini from anywhere — through Hugging Face

Pollen's own way: the robot and Studio connect to Pollen's relay on Hugging
Face, signed in with a Hugging Face account. Nothing to host yourself, but
it ties remote access to Hugging Face. To keep everything on your own
account instead, see [the Cloudflare guide](remote-access-cloudflare.md).

What it gives you: live video, voice and moves from anywhere. Robot
commands that go through the REST API (volume, emotions, status) and the
relay MCP server are **not** available through Hugging Face's relay; they
need your own relay.

## Steps

1. **On the robot, sign in to Hugging Face** in Pollen's robot dashboard
   (`http://reachy-mini.local`). That is the account its relay connection
   uses.
2. **In Studio:** *AI & connections → Use your robots from anywhere → Hugging Face.*
   Create a token at <https://huggingface.co/settings/tokens> (type **Read**,
   the same account as the robot), paste it, **Save**.
3. **On the robot (once, at home):** *Settings → Robots → your robot → Advanced → Set up remote
   access on the robot.* With Studio's private robot software this turns on only the
   Hugging Face relay and its TURN service; telemetry and the rest of offline
   mode stay off.
4. **When you're away:** nothing to do. Studio tries the robot on the network you're
   on first and, when it doesn't answer there, reaches it through Hugging Face's relay
   by itself. To have Studio connect only when you press Connect, turn on *Disable
   automatic connections* (AI & connections, Connecting to your robots).

## Privacy

Hugging Face sees who connects to which robot and when. Video and audio are
end-to-end encrypted by WebRTC and pass through Hugging Face's TURN service
only when a direct connection isn't possible.
