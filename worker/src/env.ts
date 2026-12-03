/** Worker settings. Secrets are set with `wrangler secret put NAME` (or by Studio). */
export interface Env {
    HUB: DurableObjectNamespace;

    /** Relay key: robots and Studio sign in with `Bearer <RELAY_KEY>.<device>`. Required. */
    RELAY_KEY?: string;
    /** MCP access token for AI apps (`Authorization: Bearer <MCP_TOKEN>`). MCP is off without it. */
    MCP_TOKEN?: string;
    /** The robot's access token, used by the MCP tools to control it. */
    ROBOT_TOKEN?: string;
    /** Per-robot access tokens as JSON, e.g. {"reachy_mini": "..."}; overrides ROBOT_TOKEN. */
    ROBOT_TOKENS?: string;
    /** Robot the MCP tools use when the AI doesn't name one (default: the only / first online robot). */
    DEFAULT_ROBOT?: string;

    /** Cloudflare Realtime TURN key (optional: without it only STUN is offered). */
    TURN_KEY_ID?: string;
    TURN_KEY_API_TOKEN?: string;

    /** Text-to-speech for the MCP `speak` tool: any OpenAI-compatible /audio/speech server. */
    TTS_URL?: string;
    TTS_API_KEY?: string;
    TTS_MODEL?: string;
    TTS_VOICE?: string;
    TTS_FORMAT?: string;

    /** Tunables (seconds); defaults match Hugging Face's relay. */
    SSE_GRACE_SECONDS?: string;
    PRODUCER_LEASE_SECONDS?: string;
}

export const VERSION = '0.1.0';
