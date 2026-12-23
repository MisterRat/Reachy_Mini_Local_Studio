/**
 * The relay hub: one Durable Object holding every connection of this Worker.
 *
 * 1. Signalling, wire-compatible with Hugging Face's Reachy Mini relay
 *    (`GET /events` SSE, `POST /send`, `GET /api/robot-status`), so the robot
 *    daemon and the JS SDK work against it unchanged. Same rules: one peer per
 *    token, producer lease + sweep, SSE reconnect grace with queued messages,
 *    stable-id eviction, busy/free broadcasts, consumer self-replacement.
 *    This is an independent implementation of the protocol (no code copied).
 *    Single owner: everyone holding the relay key is the same "user".
 *
 * 2. Robot command relay (our addition): a robot dials out with a WebSocket
 *    (`/robot/link?name=…`); HTTP requests to `/robots/<name>/…` are passed
 *    down that socket to the robot's local API and the answers come back.
 */

import { detail, json, robotTokenFor } from './auth';
import type { Env } from './env';

const HEARTBEAT_S = 10;
const SWEEP_EVERY_MS = 5_000;
const PING_EVERY_MS = 25_000;
const SELF_ENDED_MAX = 16;
const LINK_TIMEOUT_MS = 30_000;
/** Raw bytes per WebSocket frame on the robot link (base64 stays under 1 MiB). */
export const LINK_CHUNK = 256 * 1024;

/** What the MCP `speak` tool sounds like on one robot. */
export interface RobotVoice { voice: string; fallback: string; speed: number }

type Msg = Record<string, unknown> & { type?: string };

interface Peer {
    id: string;
    token: string;
    role: 'producer' | 'listener' | 'consumer' | null;
    meta: Record<string, unknown>;
    queue: Msg[];
    writer: SseWriter | null;
    generation: number;
    sessionId: string | null;
    partnerId: string | null;
    lastSeen: number;
    detachedAt: number | null;
    graceDeadline: number | null;
    selfEnded: string[];
}

interface Pending {
    resolve: (r: Response) => void;
    reject: (e: Error) => void;
    status?: number;
    headers?: Record<string, string>;
    chunks: Uint8Array[];
    timer: ReturnType<typeof setTimeout>;
    ws: WebSocket;
}

const enc = new TextEncoder();

export class Hub implements DurableObject {
    private peers = new Map<string, Peer>();
    private tokenToPeer = new Map<string, string>();
    private producers = new Set<string>();
    private sessions = new Map<string, [producer: string, consumer: string]>();
    private sweeper: ReturnType<typeof setInterval> | null = null;
    private pinger: ReturnType<typeof setInterval> | null = null;
    private pending = new Map<number, Pending>();
    private nextId = 1;
    private readonly graceMs: number;
    private readonly leaseMs: number;

    constructor(private ctx: DurableObjectState, private env: Env) {
        this.graceMs = 1000 * Math.max(0, Number(env.SSE_GRACE_SECONDS ?? 15));
        this.leaseMs = 1000 * Math.max(1, Number(env.PRODUCER_LEASE_SECONDS ?? 30));
        // Keep-alive frames from robots never wake a hibernated object.
        ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair('ping', 'pong'));
    }

    async fetch(req: Request): Promise<Response> {
        const url = new URL(req.url);
        const token = req.headers.get('X-Relay-Token') ?? '';
        const p = url.pathname;
        if (p === '/events' && req.method === 'GET') return this.events(token);
        if (p === '/send' && req.method === 'POST') return this.send(token, req);
        if (p === '/api/robot-status' && req.method === 'GET') return json({ robots: this.robotStatus() });
        if (p === '/api/robots' && req.method === 'GET') return json({ robots: this.linkedRobots() });
        if (p === '/speech' && req.method === 'GET') return json({ robots: await this.voices() });
        if (p === '/speech' && req.method === 'PUT') return this.saveVoices(req);
        if (p === '/robot/link') return this.acceptLink(req, url);
        const m = /^\/robots\/([^/]+)(\/.*)$/.exec(p);
        if (m) return this.forward(decodeURIComponent(m[1]!), m[2]! + url.search, req);
        return detail(404, 'Not found');
    }

    // ================================================================ voices for the MCP `speak` tool

    private async voices(): Promise<Record<string, RobotVoice>> {
        return (await this.ctx.storage.get<Record<string, RobotVoice>>('voices')) ?? {};
    }

    /** Studio says which voice each robot's personality has; robots it doesn't name keep theirs. */
    private async saveVoices(req: Request): Promise<Response> {
        let body: { robots?: unknown } | null;
        try {
            body = await req.json();
        } catch {
            return detail(400, 'Invalid JSON');
        }
        const robots = body?.robots;
        if (!robots || typeof robots !== 'object' || Array.isArray(robots)) return detail(400, 'robots must be an object');
        const all = await this.voices();
        for (const [name, v] of Object.entries(robots as Record<string, Partial<RobotVoice> | null>)) {
            const speed = Number(v?.speed ?? 1);
            if (!name || name.length > 64 || typeof v?.voice !== 'string' || !v.voice || v.voice.length > 500
                || !(speed >= 0.25 && speed <= 4)) return detail(400, `Not a voice for ${name.slice(0, 64)}`);
            const fallback = typeof v.fallback === 'string' ? v.fallback.slice(0, 500) : '';
            all[name.toLowerCase()] = { voice: v.voice, fallback, speed };
        }
        if (Object.keys(all).length > 100) return detail(400, 'Too many robots');
        await this.ctx.storage.put('voices', all);
        return json({ ok: true });
    }

    // ================================================================ signalling

    private now = () => Date.now();

    private peerFor(token: string): Peer {
        const existing = this.peers.get(this.tokenToPeer.get(token) ?? '');
        if (existing) {
            existing.lastSeen = this.now();
            return existing;
        }
        const peer: Peer = {
            id: crypto.randomUUID(), token, role: null, meta: {}, queue: [], writer: null,
            generation: 0, sessionId: null, partnerId: null, lastSeen: this.now(),
            detachedAt: null, graceDeadline: null, selfEnded: [],
        };
        this.peers.set(peer.id, peer);
        this.tokenToPeer.set(token, peer.id);
        this.startTimers();
        return peer;
    }

    private async events(token: string): Promise<Response> {
        const peer = this.peerFor(token);
        const supersededAttached = peer.generation > 0 && peer.detachedAt === null;

        // Attach: new generation, carry queued messages over (minus endSession
        // frames for sessions this peer ended itself), arm the grace deadline.
        peer.generation += 1;
        const generation = peer.generation;
        const carried = peer.queue.filter((m) => !(m.type === 'endSession'
            && peer.selfEnded.includes(String(m.sessionId)) && !this.sessions.has(String(m.sessionId))));
        peer.queue = [];
        const old = peer.writer;
        peer.writer = null;
        if (old) old.close().catch(() => {});
        if (this.graceMs > 0) peer.graceDeadline = this.now() + this.graceMs;
        if (supersededAttached && this.graceMs > 0 && this.isProducerSide(peer)) {
            this.endSessionAtDetach(peer);
        }

        const writer = new SseWriter(() => this.streamClosed(peer, generation));
        const frame = (m: Msg) => writer.write(enc.encode(`event: message\ndata: ${JSON.stringify(m)}\n\n`));

        frame({ type: 'welcome', peerId: peer.id, username: 'owner',
                recommended_heartbeat_interval_seconds: HEARTBEAT_S });
        frame({ type: 'list', producers: this.producerList() });
        for (const m of carried) frame(m);

        // Stream started: reattach.
        peer.writer = writer;
        peer.graceDeadline = null;
        peer.detachedAt = null;

        return new Response(writer.readable, {
            headers: {
                'Content-Type': 'text/event-stream',
                'Cache-Control': 'no-cache, no-transform',
                'X-Accel-Buffering': 'no',
            },
        });
    }

    private streamClosed(peer: Peer, generation: number) {
        if (this.peers.get(peer.id) !== peer || peer.generation !== generation) return;
        peer.writer = null;
        this.detach(peer);
    }

    private detach(peer: Peer) {
        if (this.graceMs <= 0) {
            this.disconnect(peer.id);
            return;
        }
        if (peer.detachedAt !== null) return;
        peer.detachedAt = this.now();
        peer.graceDeadline = peer.detachedAt + this.graceMs;
        if (this.isProducerSide(peer) && peer.meta.session_liveness !== 'peer') {
            this.endSessionAtDetach(peer);
        }
    }

    private isProducerSide(peer: Peer): boolean {
        const s = peer.sessionId ? this.sessions.get(peer.sessionId) : undefined;
        return !!s && s[0] === peer.id;
    }

    private endSessionAtDetach(peer: Peer) {
        const sid = peer.sessionId;
        if (!sid) return;
        peer.queue = peer.queue.filter((m) => m.sessionId !== sid);
        this.endSession(sid, undefined, peer.id);
    }

    private deliver(peerId: string, msg: Msg) {
        const peer = this.peers.get(peerId);
        if (!peer) return;
        if (peer.writer && peer.detachedAt === null) {
            peer.writer.write(enc.encode(`event: message\ndata: ${JSON.stringify(msg)}\n\n`)).catch(() => {});
        } else {
            peer.queue.push(msg);
        }
    }

    private broadcast(msg: Msg, excludeId?: string) {
        for (const id of this.peers.keys()) if (id !== excludeId) this.deliver(id, msg);
    }

    private async send(token: string, req: Request): Promise<Response> {
        const peerId = this.tokenToPeer.get(token);
        if (!peerId) return detail(400, 'Connect to /events first');
        const peer = this.peers.get(peerId);
        if (!peer) return detail(400, 'Peer not found');
        let body: unknown;
        try {
            body = await req.json();
        } catch {
            return detail(400, 'Invalid JSON');
        }
        if (this.peers.get(peerId) !== peer) return detail(400, 'Peer not found');
        if (!body || typeof body !== 'object' || Array.isArray(body)) return detail(400, 'Expected a JSON object');
        try {
            return json(this.handle(peer, body as Msg) ?? { status: 'ok' });
        } catch (e) {
            if (e instanceof BadRequest) return detail(400, e.message);
            throw e;
        }
    }

    private handle(peer: Peer, msg: Msg): Msg | null {
        peer.lastSeen = this.now();
        switch (msg.type) {
            case 'setPeerStatus': {
                const out = this.setPeerStatus(peer, msg);
                if (out) this.broadcast(out, peer.id);
                return null;
            }
            case 'list':
                return { type: 'list', producers: this.producerList() };
            case 'startSession':
                return this.startSession(peer, msg);
            case 'peer':
                this.relayPeer(peer, msg);
                return null;
            case 'endSession': {
                const sid = typeof msg.sessionId === 'string' ? msg.sessionId : '';
                this.rememberSelfEnded(peer, sid);
                if (sid) this.endSession(sid, typeof msg.reason === 'string' ? msg.reason : undefined);
                return null;
            }
            default:
                return null;
        }
    }

    private setPeerStatus(peer: Peer, msg: Msg): Msg | null {
        const roles = Array.isArray(msg.roles) ? msg.roles : [];
        const meta = msg.meta ?? {};
        if (typeof meta !== 'object' || Array.isArray(meta)) throw new BadRequest('meta must be a JSON object');
        peer.meta = meta as Record<string, unknown>;
        if (roles.includes('producer')) {
            this.evictStableIdCollisions(peer);
            peer.role = 'producer';
            this.producers.add(peer.id);
            return { type: 'peerStatusChanged', peerId: peer.id, roles: ['producer'], meta: peer.meta };
        }
        if (roles.includes('listener')) {
            peer.role = 'listener';
            return null;
        }
        // roles=[]: withdraw, keep the SSE channel.
        const wasProducer = this.producers.has(peer.id);
        if (peer.sessionId) this.endSession(peer.sessionId, 'producer_withdrew');
        this.producers.delete(peer.id);
        peer.role = null;
        return wasProducer ? { type: 'peerStatusChanged', peerId: peer.id, roles: [], meta: peer.meta } : null;
    }

    private evictStableIdCollisions(peer: Peer) {
        const ids = (['install_id', 'hardware_id'] as const)
            .filter((k) => peer.meta[k]).map((k) => [k, peer.meta[k]] as const);
        if (!ids.length) return;
        for (const oldId of [...this.producers]) {
            if (oldId === peer.id) continue;
            const old = this.peers.get(oldId);
            if (!old || !ids.some(([k, v]) => old.meta[k] === v)) continue;
            if (old.sessionId) this.endSession(old.sessionId, 'install_id_takeover');
            this.disconnect(oldId);
        }
    }

    private snapshot(p: Peer): { busy: boolean; activeApp: string | null } {
        if (!p.sessionId) {
            return { busy: p.meta.session_liveness === 'peer' && p.meta.session_active === true, activeApp: null };
        }
        const partner = p.partnerId ? this.peers.get(p.partnerId) : undefined;
        const name = partner?.meta.name;
        return { busy: true, activeApp: typeof name === 'string' ? name : null };
    }

    private producerList() {
        return [...this.producers].map((id) => this.peers.get(id)).filter((p): p is Peer => !!p)
            .map((p) => ({ id: p.id, meta: p.meta, ...this.snapshot(p) }));
    }

    private robotStatus() {
        const now = this.now();
        return [...this.producers].map((id) => this.peers.get(id)).filter((p): p is Peer => !!p)
            .map((p) => ({
                peerId: p.id,
                robotName: typeof p.meta.name === 'string' ? p.meta.name : null,
                ...this.snapshot(p),
                meta: p.meta,
                last_seen_age_seconds: Math.round((now - p.lastSeen) / 10) / 100,
                ...(p.detachedAt !== null ? { detached: true } : {}),
            }));
    }

    private startSession(peer: Peer, msg: Msg): Msg {
        const producerId = String(msg.peerId ?? '');
        const producer = this.producers.has(producerId) ? this.peers.get(producerId) : undefined;
        if (!producer) return { type: 'error', details: `Producer ${producerId} not found` };

        // A consumer re-dialling the robot it already holds replaces its own session.
        if (producer.sessionId && producer.partnerId === peer.id && peer.sessionId === producer.sessionId) {
            const old = producer.sessionId;
            this.rememberSelfEnded(peer, old);
            this.endSession(old, 'session_replaced', peer.id);
        }
        if (producer.sessionId) {
            const partner = producer.partnerId ? this.peers.get(producer.partnerId) : undefined;
            const name = partner?.meta.name;
            return { type: 'sessionRejected', reason: 'robot_busy', peerId: producerId,
                     activeApp: typeof name === 'string' && name ? name : 'another app' };
        }

        const sid = crypto.randomUUID();
        this.sessions.set(sid, [producerId, peer.id]);
        peer.sessionId = sid;
        peer.partnerId = producerId;
        peer.role = 'consumer';
        producer.sessionId = sid;
        producer.partnerId = peer.id;
        this.deliver(producerId, { type: 'startSession', peerId: peer.id, sessionId: sid });
        const name = peer.meta.name;
        this.broadcast({ type: 'sessionStateChanged', peerId: producerId, busy: true,
                         activeApp: typeof name === 'string' ? name : null, meta: producer.meta }, peer.id);
        return { type: 'sessionStarted', peerId: producerId, sessionId: sid };
    }

    private relayPeer(peer: Peer, msg: Msg) {
        const sid = String(msg.sessionId ?? '');
        const s = this.sessions.get(sid);
        if (!s) return;
        const [producerId, consumerId] = s;
        const target = peer.id === producerId ? consumerId : producerId;
        const { type: _t, sessionId: _s, ...rest } = msg;
        this.deliver(target, { type: 'peer', sessionId: sid, ...rest });
    }

    private endSession(sid: string, reason?: string, skipNotify?: string) {
        const s = this.sessions.get(sid);
        if (!s) return;
        const [producerId, consumerId] = s;
        const out: Msg = { type: 'endSession', sessionId: sid };
        if (reason !== undefined) out.reason = reason;
        for (const id of [producerId, consumerId]) {
            const p = this.peers.get(id);
            if (!p) continue;
            p.sessionId = null;
            p.partnerId = null;
            if (id !== skipNotify) this.deliver(id, out);
        }
        this.sessions.delete(sid);
        const producer = this.peers.get(producerId);
        this.broadcast({ type: 'sessionStateChanged', peerId: producerId, busy: false, activeApp: null,
                         meta: producer?.meta ?? {} });
    }

    private rememberSelfEnded(peer: Peer, sid: string) {
        if (!sid) return;
        if (!peer.selfEnded.includes(sid)) {
            peer.selfEnded.push(sid);
            if (peer.selfEnded.length > SELF_ENDED_MAX) peer.selfEnded.shift();
        }
        peer.queue = peer.queue.filter((m) => !(m.type === 'endSession' && m.sessionId === sid));
    }

    private disconnect(peerId: string) {
        const peer = this.peers.get(peerId);
        if (!peer) {
            this.producers.delete(peerId);
            return;
        }
        peer.graceDeadline = null;
        peer.detachedAt = null;
        if (peer.sessionId) this.endSession(peer.sessionId);
        const wasProducer = this.producers.delete(peerId);
        if (this.tokenToPeer.get(peer.token) === peerId) this.tokenToPeer.delete(peer.token);
        this.peers.delete(peerId);
        peer.writer?.close().catch(() => {});
        peer.writer = null;
        if (wasProducer) this.broadcast({ type: 'peerStatusChanged', peerId, roles: [], meta: peer.meta }, peerId);
        if (!this.peers.size) this.stopTimers();
    }

    /**
     * Grace expiry, then the stale sweeps. Unlike Hugging Face's relay (which
     * only sweeps robots that advertise a hardware_id), every robot silent for
     * a full lease is dropped: robots on this relay run the fork's daemon,
     * which heartbeats every 10 s, and a hang-up is not always visible
     * through Cloudflare's proxies. Apps silent for three leases and not in a
     * session are forgotten too (they re-register on their next connect).
     */
    sweep() {
        const now = this.now();
        for (const p of [...this.peers.values()]) {
            if (p.graceDeadline !== null && now >= p.graceDeadline) {
                p.graceDeadline = null;
                this.disconnect(p.id);
            }
        }
        for (const id of [...this.producers]) {
            const p = this.peers.get(id);
            if (p && p.detachedAt === null && now - p.lastSeen > this.leaseMs) this.disconnect(id);
        }
        for (const p of [...this.peers.values()]) {
            if (!this.producers.has(p.id) && !p.sessionId && p.detachedAt === null
                && now - p.lastSeen > 3 * this.leaseMs) this.disconnect(p.id);
        }
    }

    private startTimers() {
        this.sweeper ??= setInterval(() => this.sweep(), SWEEP_EVERY_MS);
        this.pinger ??= setInterval(() => {
            for (const p of this.peers.values()) {
                p.writer?.write(enc.encode('event: ping\ndata: \n\n')).catch(() => {});
            }
        }, PING_EVERY_MS);
    }

    private stopTimers() {
        if (this.sweeper) clearInterval(this.sweeper);
        if (this.pinger) clearInterval(this.pinger);
        this.sweeper = this.pinger = null;
    }

    // ================================================================ robot command relay

    private acceptLink(req: Request, url: URL): Response {
        if (req.headers.get('Upgrade')?.toLowerCase() !== 'websocket') return detail(426, 'Expected a WebSocket');
        const name = (url.searchParams.get('name') ?? '').trim();
        if (!name || name.length > 64) return detail(400, 'name is required');
        for (const old of this.ctx.getWebSockets(name)) old.close(4000, 'replaced by a newer connection');
        const pair = new WebSocketPair();
        this.ctx.acceptWebSocket(pair[1], [name]);
        pair[1].serializeAttachment({ name, since: Date.now() });
        return new Response(null, { status: 101, webSocket: pair[0] });
    }

    private linkedRobots() {
        const out = new Map<string, { name: string; since: string }>();
        for (const ws of this.ctx.getWebSockets()) {
            const a = ws.deserializeAttachment() as { name: string; since: number } | null;
            if (a) out.set(a.name, { name: a.name, since: new Date(a.since).toISOString() });
        }
        return [...out.values()];
    }

    private linkFor(name: string): WebSocket | undefined {
        const exact = this.ctx.getWebSockets(name);
        if (exact.length) return exact[exact.length - 1];
        const lower = name.toLowerCase();
        return this.ctx.getWebSockets().find((ws) =>
            (ws.deserializeAttachment() as { name?: string } | null)?.name?.toLowerCase() === lower);
    }

    private async forward(name: string, path: string, req: Request): Promise<Response> {
        const ws = this.linkFor(name);
        if (!ws) return detail(502, `Robot ${name} is not connected to the relay`);
        const id = this.nextId++;
        const headers: Record<string, string> = {};
        for (const [k, v] of req.headers) {
            const key = k.toLowerCase();
            if (['host', 'authorization', 'x-relay-token', 'connection', 'cf-connecting-ip',
                 'content-length', 'accept-encoding'].includes(key) || key.startsWith('cf-')) continue;
            headers[key] = v;
        }
        // A Studio with only the relay key (another computer): the relay vouches with the
        // robot's token it keeps, as its MCP does.
        if (!headers['x-reachy-token']) {
            const tok = robotTokenFor(this.env, name);
            if (tok) headers['x-reachy-token'] = tok;
        }
        const body = req.body ? new Uint8Array(await req.arrayBuffer()) : null;
        const done = new Promise<Response>((resolve, reject) => {
            const timer = setTimeout(() => {
                this.pending.delete(id);
                reject(new Error('timeout'));
            }, LINK_TIMEOUT_MS);
            this.pending.set(id, { resolve, reject, chunks: [], timer, ws });
        });
        const parts = body && body.length ? chunk(body) : [null];
        try {
            parts.forEach((part, i) => ws.send(JSON.stringify(i === 0
                ? { t: 'req', id, method: req.method, path, headers, body: part && b64(part), more: i < parts.length - 1 }
                : { t: 'body', id, body: b64(part!), more: i < parts.length - 1 })));
        } catch {
            this.settle(id, undefined, new Error('send failed'));
            return detail(502, `Robot ${name} connection dropped`);
        }
        try {
            return await done;
        } catch (e) {
            return detail((e as Error).message === 'timeout' ? 504 : 502,
                `Robot ${name} did not answer (${(e as Error).message})`);
        }
    }

    private settle(id: number, res?: Response, err?: Error) {
        const p = this.pending.get(id);
        if (!p) return;
        clearTimeout(p.timer);
        this.pending.delete(id);
        if (res) p.resolve(res);
        else p.reject(err ?? new Error('closed'));
    }

    async webSocketMessage(_ws: WebSocket, data: string | ArrayBuffer) {
        if (typeof data !== 'string') return;
        let m: { t?: string; id?: number; status?: number; headers?: Record<string, string>; body?: string | null; more?: boolean };
        try {
            m = JSON.parse(data);
        } catch {
            return;
        }
        const p = typeof m.id === 'number' ? this.pending.get(m.id) : undefined;
        if (!p) return;
        if (m.t === 'res') {
            p.status = m.status ?? 502;
            p.headers = m.headers ?? {};
        }
        if ((m.t === 'res' || m.t === 'body') && m.body) p.chunks.push(unb64(m.body));
        if (m.more) return;
        const total = p.chunks.reduce((n, c) => n + c.length, 0);
        const out = new Uint8Array(total);
        let off = 0;
        for (const c of p.chunks) { out.set(c, off); off += c.length; }
        const headers = new Headers();
        for (const [k, v] of Object.entries(p.headers ?? {})) {
            if (!['content-length', 'transfer-encoding', 'connection', 'content-encoding'].includes(k.toLowerCase())) headers.set(k, v);
        }
        const nullBody = [101, 204, 205, 304].includes(p.status ?? 502);
        this.settle(m.id!, new Response(nullBody ? null : out, { status: p.status ?? 502, headers }));
    }

    async webSocketClose(ws: WebSocket, code: number) {
        for (const [id, p] of this.pending) if (p.ws === ws) this.settle(id, undefined, new Error('robot disconnected'));
        try { ws.close(code === 1005 ? 1000 : code, 'closed'); } catch { /* already closed */ }
    }

    async webSocketError(ws: WebSocket) {
        await this.webSocketClose(ws, 1011);
    }
}

class BadRequest extends Error {}

/**
 * Server-Sent Events body. `onGone` runs once when the client hangs up
 * (stream cancelled) or a write fails; `close()` ends it from our side.
 */
class SseWriter {
    readonly readable: ReadableStream<Uint8Array>;
    private ctrl!: ReadableStreamDefaultController<Uint8Array>;
    private done = false;

    constructor(private onGone: () => void) {
        this.readable = new ReadableStream<Uint8Array>({
            start: (c) => { this.ctrl = c; },
            cancel: () => this.gone(),
        });
    }

    write(chunk: Uint8Array): Promise<void> {
        if (this.done) return Promise.resolve();
        try {
            this.ctrl.enqueue(chunk);
        } catch {
            this.gone();
        }
        return Promise.resolve();
    }

    close(): Promise<void> {
        if (!this.done) {
            this.done = true;
            try { this.ctrl.close(); } catch { /* already closed */ }
        }
        return Promise.resolve();
    }

    private gone() {
        if (this.done) return;
        this.done = true;
        this.onGone();
    }
}

function chunk(b: Uint8Array): Uint8Array[] {
    const out: Uint8Array[] = [];
    for (let i = 0; i < b.length; i += LINK_CHUNK) out.push(b.subarray(i, i + LINK_CHUNK));
    return out;
}

export function b64(b: Uint8Array): string {
    let s = '';
    for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode(...b.subarray(i, i + 0x8000));
    return btoa(s);
}

export function unb64(s: string): Uint8Array {
    const bin = atob(s);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
}
