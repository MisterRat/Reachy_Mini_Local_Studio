/**
 * Reachy Mini relay on your own Cloudflare account.
 *
 *   GET  /events, POST /send, GET /api/robot-status   signalling (Hugging Face-compatible)
 *   GET|POST /turn/credentials                        STUN/TURN servers (Cloudflare Realtime)
 *   GET  /robot/link?name=…  (WebSocket)              a robot dials out for its command relay
 *   ANY  /robots/<name>/…                             reach a robot's local API through its link
 *   GET  /api/robots                                  robots with a command link
 *   PUT  /speech                                      voice and speed `speak` uses per robot (from Studio)
 *   POST /mcp                                         MCP server (MCP_TOKEN)
 *   GET  /health                                      public: is the relay up
 *
 * Every route but /health and /mcp needs `Authorization: Bearer <RELAY_KEY>[.<device>]`.
 */

import { bearer, detail, json, relayTokenOk } from './auth';
import { VERSION, type Env } from './env';
import { Hub } from './hub';
import { handleMcp } from './mcp';
import { iceServers } from './turn';

export { Hub };

const CORS = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET, POST, PUT, PATCH, DELETE, OPTIONS',
    'Access-Control-Allow-Headers': 'Authorization, Content-Type, Accept, X-Reachy-Token, Mcp-Protocol-Version, Mcp-Session-Id',
    'Access-Control-Expose-Headers': 'WWW-Authenticate, Mcp-Session-Id',
    'Access-Control-Max-Age': '86400',
};

function withCors(res: Response): Response {
    if (res.status === 101) return res;
    const out = new Response(res.body, res);
    for (const [k, v] of Object.entries(CORS)) out.headers.set(k, v);
    return out;
}

export default {
    async fetch(req: Request, env: Env): Promise<Response> {
        if (req.method === 'OPTIONS') return new Response(null, { status: 204, headers: CORS });
        return withCors(await route(req, env));
    },
} satisfies ExportedHandler<Env>;

async function route(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);
    const path = url.pathname.replace(/\/+$/, '') || '/';
    const hub = env.HUB.get(env.HUB.idFromName('hub'));

    if (path === '/health' || path === '/') {
        return json({ ok: true, app: 'reachy-mini-relay', version: VERSION,
                      relay: !!env.RELAY_KEY, mcp: !!env.MCP_TOKEN, turn: !!(env.TURN_KEY_ID && env.TURN_KEY_API_TOKEN) });
    }
    if (path === '/mcp') return handleMcp(req, env, hub);

    if (!env.RELAY_KEY) return detail(503, 'Relay not set up: RELAY_KEY is missing');
    const token = bearer(req);
    if (!relayTokenOk(token, env.RELAY_KEY)) {
        return detail(401, 'Invalid token', { 'WWW-Authenticate': 'Bearer realm="reachy-mini-relay"' });
    }

    if (path === '/turn/credentials') {
        const ttl = Math.min(Math.max(Number(url.searchParams.get('ttl') ?? 86400) || 86400, 600), 172800);
        try {
            return json({ iceServers: await iceServers(env, ttl) });
        } catch (e) {
            return detail(502, `TURN credentials failed: ${(e as Error).message}`);
        }
    }

    const fwd = new Request(new URL(url.pathname + url.search, 'https://hub'), req);
    fwd.headers.set('X-Relay-Token', token!);
    return hub.fetch(fwd);
}
