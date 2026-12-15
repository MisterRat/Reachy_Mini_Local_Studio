# SDK fixes not yet in a fork release

The web UI is built against the fork's JavaScript SDK at `FORK_REF`
(`reachy_studio/fork_version.py`). Fixes Studio needs before the next fork
release live here as patches; CI applies every `*.patch` to the SDK checkout
(tests excluded, as CI only checks out `ts/`). For a local build, apply them
in `../reachy_mini` with `git apply web/sdk-patches/*.patch`.

When a fork release includes a patch, delete it here in the pull request that
moves `FORK_REF` to that release.

| patch | fixes |
|---|---|
| `0001-end-abandoned-sessions.patch` | On a slow link a startSession reply can arrive after its 8 s timeout. The robot still started that session and streamed video to nobody, and each re-dial added one more stream until the Wi-Fi choked (seen: 7 at once, 3 s ping). Late replies are now flagged and those sessions ended on the robot. |
