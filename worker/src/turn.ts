import type { Env } from './env';

const STUN = { urls: ['stun:stun.cloudflare.com:3478'] };

/**
 * ICE servers for both ends of a video session. With a Cloudflare Realtime
 * TURN key: short-lived TURN credentials (plus Cloudflare's STUN); without
 * one, STUN only (direct connections, no relay when they fail).
 */
export async function iceServers(env: Env, ttl: number): Promise<unknown[]> {
    if (!env.TURN_KEY_ID || !env.TURN_KEY_API_TOKEN) return [STUN];
    const r = await fetch(
        `https://rtc.live.cloudflare.com/v1/turn/keys/${encodeURIComponent(env.TURN_KEY_ID)}/credentials/generate-ice-servers`,
        {
            method: 'POST',
            headers: { Authorization: `Bearer ${env.TURN_KEY_API_TOKEN}`, 'Content-Type': 'application/json' },
            body: JSON.stringify({ ttl }),
        },
    );
    if (!r.ok) throw new Error(`Cloudflare answered HTTP ${r.status}`);
    const body = (await r.json()) as { iceServers?: unknown };
    const servers = Array.isArray(body.iceServers) ? body.iceServers : [body.iceServers];
    return servers.filter(Boolean);
}
