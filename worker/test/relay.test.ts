import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { createServer } from 'node:http';
import { MCP_TOKEN, RELAY_KEY, ROBOT_TOKEN, Sse, send, sleep, startWorker, type DevWorker } from './helpers';

let w: DevWorker;
beforeAll(async () => { w = await startWorker(); }, 60_000);
afterAll(() => w?.stop());

const ROBOT = `${RELAY_KEY}.robot-1`;
const ROBOT2 = `${RELAY_KEY}.robot-2`;
const APP = `${RELAY_KEY}.studio-1`;
const APP2 = `${RELAY_KEY}.studio-2`;
const meta = (name: string, hardware_id = `hw-${name}`) => ({ name, hardware_id, transport: 'wifi' });

async function robotOnline(token = ROBOT, name = 'reachy_mini', hw?: string) {
    const sse = await Sse.open(w.url, token);
    const welcome = await sse.next((m) => m.type === 'welcome');
    await sse.next((m) => m.type === 'list');
    await send(w.url, token, { type: 'setPeerStatus', roles: ['producer'], meta: meta(name, hw) });
    return { sse, id: welcome.peerId as string };
}

async function appOnline(token = APP, name = 'Studio') {
    const sse = await Sse.open(w.url, token);
    const welcome = await sse.next((m) => m.type === 'welcome');
    const list = await sse.next((m) => m.type === 'list');
    await send(w.url, token, { type: 'setPeerStatus', roles: ['listener'], meta: { name } });
    return { sse, id: welcome.peerId as string, list };
}

describe('access', () => {
    it('serves /health without a token', async () => {
        const r = await fetch(`${w.url}/health`);
        expect(await r.json()).toMatchObject({ ok: true, relay: true, mcp: true, turn: false });
    });

    it('refuses missing and wrong relay keys', async () => {
        expect((await fetch(`${w.url}/api/robot-status`)).status).toBe(401);
        const wrong = await fetch(`${w.url}/api/robot-status`, { headers: { Authorization: 'Bearer nope' } });
        expect(wrong.status).toBe(401);
        expect(wrong.headers.get('WWW-Authenticate')).toContain('Bearer');
        const prefix = await fetch(`${w.url}/api/robot-status`, { headers: { Authorization: `Bearer ${RELAY_KEY}x.y` } });
        expect(prefix.status).toBe(401);
        const ok = await fetch(`${w.url}/api/robot-status`, { headers: { Authorization: `Bearer ${RELAY_KEY}` } });
        expect(ok.status).toBe(200);
    });

    it('never takes the key from the query string', async () => {
        expect((await fetch(`${w.url}/api/robot-status?token=${RELAY_KEY}`)).status).toBe(401);
    });

    it('answers CORS preflights for browsers', async () => {
        const r = await fetch(`${w.url}/events`, { method: 'OPTIONS' });
        expect(r.status).toBe(204);
        expect(r.headers.get('Access-Control-Allow-Headers')).toContain('Authorization');
    });

    it('offers STUN only without a TURN key', async () => {
        const r = await fetch(`${w.url}/turn/credentials?ttl=600`, { headers: { Authorization: `Bearer ${ROBOT}` } });
        expect(await r.json()).toEqual({ iceServers: [{ urls: ['stun:stun.cloudflare.com:3478'] }] });
    });
});

describe('signalling (Hugging Face protocol)', () => {
    it('requires /events before /send', async () => {
        const r = await send(w.url, `${RELAY_KEY}.never-connected`, { type: 'list' });
        expect(r.status).toBe(400);
        expect(String(r.body.detail)).toContain('Connect to /events first');
    });

    it('registers a robot, lists it and runs a full session', async () => {
        const app = await appOnline();
        const robot = await robotOnline();
        const changed = await app.sse.next((m) => m.type === 'peerStatusChanged');
        expect(changed).toMatchObject({ peerId: robot.id, roles: ['producer'], meta: meta('reachy_mini') });

        const status = await (await fetch(`${w.url}/api/robot-status`, { headers: { Authorization: `Bearer ${APP}` } })).json() as { robots: Array<Record<string, unknown>> };
        expect(status.robots).toHaveLength(1);
        expect(status.robots[0]).toMatchObject({ peerId: robot.id, robotName: 'reachy_mini', busy: false, activeApp: null });

        const started = await send(w.url, APP, { type: 'startSession', peerId: robot.id });
        expect(started.body).toMatchObject({ type: 'sessionStarted', peerId: robot.id });
        const sid = started.body.sessionId as string;
        expect(await robot.sse.next((m) => m.type === 'startSession')).toEqual({ type: 'startSession', peerId: app.id, sessionId: sid });

        // SDP / ICE relay, both directions.
        await send(w.url, ROBOT, { type: 'peer', sessionId: sid, sdp: { type: 'offer', sdp: 'v=0 offer' } });
        expect(await app.sse.next((m) => m.type === 'peer')).toEqual({ type: 'peer', sessionId: sid, sdp: { type: 'offer', sdp: 'v=0 offer' } });
        await send(w.url, APP, { type: 'peer', sessionId: sid, ice: { candidate: 'c', sdpMLineIndex: 0 } });
        expect(await robot.sse.next((m) => m.type === 'peer')).toEqual({ type: 'peer', sessionId: sid, ice: { candidate: 'c', sdpMLineIndex: 0 } });

        // Busy for everyone else.
        const other = await appOnline(APP2, 'Other app');
        expect(other.list.producers).toEqual([expect.objectContaining({ id: robot.id, busy: true, activeApp: 'Studio' })]);
        const rejected = await send(w.url, APP2, { type: 'startSession', peerId: robot.id });
        expect(rejected.body).toEqual({ type: 'sessionRejected', reason: 'robot_busy', peerId: robot.id, activeApp: 'Studio' });

        await send(w.url, APP, { type: 'endSession', sessionId: sid, reason: 'client_stop' });
        expect(await robot.sse.next((m) => m.type === 'endSession')).toEqual({ type: 'endSession', sessionId: sid, reason: 'client_stop' });
        expect(await other.sse.next((m) => m.type === 'sessionStateChanged' && m.busy === false)).toMatchObject({ peerId: robot.id });

        // Withdraw.
        await send(w.url, ROBOT, { type: 'setPeerStatus', roles: [], meta: meta('reachy_mini') });
        expect(await other.sse.next((m) => m.type === 'peerStatusChanged' && Array.isArray(m.roles) && m.roles.length === 0))
            .toMatchObject({ peerId: robot.id });
        for (const c of [app, robot, other]) c.sse.close();
    });

    it('lets a consumer replace its own session', async () => {
        const robot = await robotOnline(ROBOT, 'replace_bot', 'hw-replace');
        const app = await appOnline(`${RELAY_KEY}.studio-replace`);
        const tok = `${RELAY_KEY}.studio-replace`;
        const first = await send(w.url, tok, { type: 'startSession', peerId: robot.id });
        const second = await send(w.url, tok, { type: 'startSession', peerId: robot.id });
        expect(second.body.type).toBe('sessionStarted');
        expect(second.body.sessionId).not.toBe(first.body.sessionId);
        expect(await robot.sse.next((m) => m.type === 'endSession')).toMatchObject({ sessionId: first.body.sessionId, reason: 'session_replaced' });
        await send(w.url, ROBOT, { type: 'setPeerStatus', roles: [], meta: {} });
        robot.sse.close(); app.sse.close();
    });

    it('rejects a non-object meta', async () => {
        const sse = await Sse.open(w.url, `${RELAY_KEY}.bad-meta`);
        await sse.next((m) => m.type === 'welcome');
        const r = await send(w.url, `${RELAY_KEY}.bad-meta`, { type: 'setPeerStatus', roles: ['producer'], meta: 'x' });
        expect(r.status).toBe(400);
        sse.close();
    });

    it('evicts the older robot with the same hardware id', async () => {
        const app = await appOnline(`${RELAY_KEY}.studio-evict`);
        const a = await robotOnline(`${RELAY_KEY}.robot-old`, 'twin', 'hw-twin');
        const b = await robotOnline(`${RELAY_KEY}.robot-new`, 'twin', 'hw-twin');
        await app.sse.next((m) => m.type === 'peerStatusChanged' && m.peerId === a.id && (m.roles as string[]).length === 0);
        const status = await (await fetch(`${w.url}/api/robot-status`, { headers: { Authorization: `Bearer ${APP}` } })).json() as { robots: Array<{ peerId: string }> };
        expect(status.robots.map((r) => r.peerId)).toContain(b.id);
        expect(status.robots.map((r) => r.peerId)).not.toContain(a.id);
        await send(w.url, `${RELAY_KEY}.robot-new`, { type: 'setPeerStatus', roles: [], meta: {} });
        a.sse.close(); b.sse.close(); app.sse.close();
    });

    it('takes a robot back on the same token with the same peer id', async () => {
        const app = await appOnline(`${RELAY_KEY}.studio-grace`);
        const tok = `${RELAY_KEY}.robot-grace`;
        const robot = await robotOnline(tok, 'grace_bot', 'hw-grace');
        const started = await send(w.url, `${RELAY_KEY}.studio-grace`, { type: 'startSession', peerId: robot.id });
        expect(started.body.type).toBe('sessionStarted');
        // The robot reconnects while its old stream may still look alive (half-open):
        // same peer, and its session ends (its relay dropped it), as on Hugging Face.
        const back = await Sse.open(w.url, tok);
        expect((await back.next((m) => m.type === 'welcome')).peerId).toBe(robot.id);
        expect(await app.sse.next((m) => m.type === 'endSession')).toMatchObject({ sessionId: started.body.sessionId });
        await send(w.url, tok, { type: 'setPeerStatus', roles: [], meta: {} });
        back.close(); robot.sse.close(); app.sse.close();
    });

    it('sweeps a silent robot after its lease', async () => {
        const app = await appOnline(`${RELAY_KEY}.studio-lease`);
        const robot = await robotOnline(`${RELAY_KEY}.robot-lease`, 'silent_bot', 'hw-silent');
        await app.sse.next((m) => m.type === 'peerStatusChanged' && m.peerId === robot.id && (m.roles as string[]).length === 0, 15_000);
        robot.sse.close(); app.sse.close();
    }, 20_000);
});

describe('robot command relay', () => {
    async function fakeRobot(name: string, handler: (req: Record<string, unknown>, body: Uint8Array) => { status: number; headers?: Record<string, string>; body?: Uint8Array }, base = w.url) {
        const ws = new WebSocket(`${base.replace('http', 'ws')}/robot/link?name=${name}`,
            { headers: { Authorization: `Bearer ${RELAY_KEY}.link-${name}` } } as unknown as string[]);
        const reqs = new Map<number, { head: Record<string, unknown>; parts: Uint8Array[] }>();
        const seen: Array<Record<string, unknown>> = [];
        ws.addEventListener('message', (ev) => {
            const m = JSON.parse(String(ev.data));
            const cur = m.t === 'req' ? { head: m, parts: [] as Uint8Array[] } : reqs.get(m.id);
            if (!cur) return;
            reqs.set(m.id, cur);
            if (m.body) cur.parts.push(Buffer.from(m.body, 'base64'));
            if (m.more) return;
            reqs.delete(m.id);
            const body = Buffer.concat(cur.parts);
            seen.push({ ...cur.head, bodyLength: body.length });
            const res = handler(cur.head, body);
            const out = res.body ?? new Uint8Array();
            const CH = 256 * 1024;
            const n = Math.max(1, Math.ceil(out.length / CH));
            for (let i = 0; i < n; i++) {
                const part = Buffer.from(out.subarray(i * CH, (i + 1) * CH)).toString('base64');
                ws.send(JSON.stringify(i === 0
                    ? { t: 'res', id: m.id, status: res.status, headers: res.headers ?? {}, body: part, more: i < n - 1 }
                    : { t: 'body', id: m.id, body: part, more: i < n - 1 }));
            }
        });
        await new Promise<void>((resolve, reject) => { ws.addEventListener('open', () => resolve()); ws.addEventListener('error', () => reject(new Error('ws error'))); });
        return { ws, seen };
    }

    it('passes requests to the robot and back, large bodies included', async () => {
        const big = new Uint8Array(700 * 1024).map((_, i) => i % 251);
        const robot = await fakeRobot('bot_a', (req, body) => {
            if (req.path === '/api/echo') return { status: 201, headers: { 'content-type': 'application/octet-stream' }, body };
            return { status: 200, headers: { 'content-type': 'application/json' }, body: new TextEncoder().encode(JSON.stringify({ volume: 42 })) };
        });
        const auth = { Authorization: `Bearer ${APP}`, 'X-Reachy-Token': 'robot-secret' };
        const r = await fetch(`${w.url}/robots/bot_a/api/volume/current?x=1`, { headers: auth });
        expect(r.status).toBe(200);
        expect(await r.json()).toEqual({ volume: 42 });
        const head = robot.seen[0]!;
        expect(head).toMatchObject({ method: 'GET', path: '/api/volume/current?x=1' });
        const headers = head.headers as Record<string, string>;
        expect(headers['x-reachy-token']).toBe('robot-secret');
        expect(headers.authorization).toBeUndefined();

        // Only the relay key (another computer's Studio): the relay adds the robot's token it keeps.
        await fetch(`${w.url}/robots/bot_a/api/volume/current`, { headers: { Authorization: `Bearer ${APP}` } });
        expect((robot.seen[1]!.headers as Record<string, string>)['x-reachy-token']).toBe(ROBOT_TOKEN);

        const echo = await fetch(`${w.url}/robots/bot_a/api/echo`, { method: 'POST', headers: auth, body: big });
        expect(echo.status).toBe(201);
        expect(new Uint8Array(await echo.arrayBuffer())).toEqual(big);

        const list = await (await fetch(`${w.url}/api/robots`, { headers: auth })).json() as { robots: Array<{ name: string }> };
        expect(list.robots.map((x) => x.name)).toContain('bot_a');
        robot.ws.close();
    });

    it('says so when the robot is not connected', async () => {
        const r = await fetch(`${w.url}/robots/nobody/api/x`, { headers: { Authorization: `Bearer ${APP}` } });
        expect(r.status).toBe(502);
    });

    it('needs the relay key to link', async () => {
        const ws = new WebSocket(`${w.url.replace('http', 'ws')}/robot/link?name=x`,
            { headers: { Authorization: 'Bearer wrong' } } as unknown as string[]);
        const outcome = await new Promise<string>((resolve) => {
            ws.addEventListener('open', () => resolve('open'));
            ws.addEventListener('error', () => resolve('refused'));
        });
        expect(outcome).toBe('refused');
    });

    describe('MCP server', () => {
        const mcp = (body: unknown, token = MCP_TOKEN) => fetch(`${w.url}/mcp`, {
            method: 'POST',
            headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' },
            body: JSON.stringify(body),
        });

        it('requires the MCP token in the Authorization header', async () => {
            const r = await mcp({ jsonrpc: '2.0', id: 1, method: 'ping' }, 'wrong');
            expect(r.status).toBe(401);
            expect(r.headers.get('WWW-Authenticate')).toContain('invalid_token');
            const relayKey = await mcp({ jsonrpc: '2.0', id: 1, method: 'ping' }, RELAY_KEY);
            expect(relayKey.status).toBe(401);
        });

        it('initializes and lists the same tools as Studio', async () => {
            const init = await (await mcp({ jsonrpc: '2.0', id: 1, method: 'initialize',
                params: { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 't', version: '1' } } })).json() as { result: Record<string, unknown> };
            expect(init.result).toMatchObject({ protocolVersion: '2025-06-18', serverInfo: { name: 'reachy-mini' } });
            expect((await mcp({ jsonrpc: '2.0', method: 'notifications/initialized' })).status).toBe(202);
            const tools = await (await mcp({ jsonrpc: '2.0', id: 2, method: 'tools/list' })).json() as { result: { tools: Array<{ name: string }> } };
            expect(tools.result.tools.map((t) => t.name)).toEqual([
                'list_robots', 'robot_status', 'get_pose', 'wake_up', 'go_to_sleep', 'move_head', 'move_antennas',
                'turn_body', 'list_emotions', 'play_emotion', 'stop_moves', 'get_volume', 'set_volume', 'speak', 'take_picture']);
        });

        it('runs tools on the robot through its link, with the robot token', async () => {
            const robot = await fakeRobot('mcp_bot', (req) => {
                const ok = (req.headers as Record<string, string>)['x-reachy-token'] === ROBOT_TOKEN;
                if (!ok) return { status: 401, body: new TextEncoder().encode('{"detail":"Invalid token"}') };
                if (req.path === '/api/volume/current') return { status: 200, body: new TextEncoder().encode('{"volume":55}') };
                return { status: 200, body: new TextEncoder().encode('{"ok":true}') };
            });
            const call = async (name: string, args: Record<string, unknown> = {}) => {
                const r = await (await mcp({ jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name, arguments: args } })).json() as { result: { content: Array<{ text: string }>; isError: boolean } };
                return { ...r.result, data: JSON.parse(r.result.content[0]!.text) };
            };
            expect((await call('get_volume', { robot: 'mcp_bot' })).data).toEqual({ volume: 55 });
            const set = await call('set_volume', { volume: 30, robot: 'MCP_BOT' });
            expect(set.isError).toBe(false);
            const setReq = robot.seen.find((s) => s.path === '/api/volume/set')!;
            expect(setReq.method).toBe('POST');
            const speak = await call('speak', { text: 'hello', robot: 'mcp_bot' });
            expect(speak.isError).toBe(true);
            expect(speak.data.error).toContain('TTS_URL');
            const missing = await call('get_volume', { robot: 'nobody' });
            expect(missing.isError).toBe(true);
            robot.ws.close();
        });

        it("speaks in the voice Studio gave for the robot's personality, at its speed", async () => {
            const asked: Array<Record<string, unknown>> = [];
            const server = createServer((req, res) => {
                let text = '';
                req.on('data', (d) => { text += d; });
                req.on('end', () => {
                    const b = JSON.parse(text) as Record<string, unknown>;
                    asked.push(b);
                    res.statusCode = b.voice === 'nobody' ? 400 : 200;
                    res.end('sound');
                });
            });
            await new Promise<void>((r) => { server.listen(0, '127.0.0.1', () => r()); });
            const port = (server.address() as { port: number }).port;
            const w2 = await startWorker({ TTS_URL: `http://127.0.0.1:${port}/v1`, TTS_VOICE: 'general' });
            try {
                const put = async (robots: unknown, key = APP) => (await fetch(`${w2.url}/speech`, { method: 'PUT',
                    headers: { Authorization: `Bearer ${key}` }, body: JSON.stringify({ robots }) })).status;
                const robot = await fakeRobot('Talker', () => ({ status: 200, body: new TextEncoder().encode('{"ok":true}') }), w2.url);
                const speak = async () => {
                    const r = await (await fetch(`${w2.url}/mcp`, { method: 'POST',
                        headers: { Authorization: `Bearer ${MCP_TOKEN}`, 'Content-Type': 'application/json' },
                        body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/call',
                                               params: { name: 'speak', arguments: { text: 'hi' } } }) })).json() as { result: { isError: boolean } };
                    expect(r.result.isError).toBe(false);
                };
                await speak(); // nothing from Studio yet
                expect(asked.at(-1)).toMatchObject({ voice: 'general' });
                expect(asked.at(-1)).not.toHaveProperty('speed');

                expect(await put({}, 'wrong')).toBe(401);
                expect(await put({}, MCP_TOKEN)).toBe(401);
                expect(await put({ Talker: { voice: 'x', speed: 99 } })).toBe(400);
                expect(await put({ talker: { voice: 'a(.1)+b(.9)', fallback: 'general', speed: 1.2 } })).toBe(200);
                await speak();
                expect(asked.at(-1)).toMatchObject({ voice: 'a(.1)+b(.9)', speed: 1.2 });

                expect(await put({ Talker: { voice: 'nobody', fallback: 'other', speed: 1 } })).toBe(200);
                await speak();
                expect(asked.slice(-2).map((b) => b.voice)).toEqual(['nobody', 'other']);
                robot.ws.close();
            } finally {
                w2.stop();
                server.close();
            }
        }, 60_000);

        it('takes a picture: the JPEG arrives whole, as an MCP image', async () => {
            const jpeg = new Uint8Array(400_000).map((_, i) => (i * 31 + (i >> 8)) & 0xff);
            const old = new TextEncoder().encode('{"detail":"Not Found"}');
            const robots = [
                await fakeRobot('cam_bot', (req) => (req.path === '/api/camera/photo'
                    && (req.headers as Record<string, string>)['x-reachy-token'] === ROBOT_TOKEN
                    ? { status: 200, body: jpeg } : { status: 401, body: old })),
                await fakeRobot('off_bot', () => ({ status: 403, body: new TextEncoder().encode('{"detail":"Pictures are turned off"}') })),
                await fakeRobot('old_bot', () => ({ status: 404, body: old })),
            ];
            const take = async (robot: string) => (await (await mcp({ jsonrpc: '2.0', id: 4, method: 'tools/call',
                params: { name: 'take_picture', arguments: { robot } } })).json() as
                { result: { content: Array<{ type: string; text?: string; data?: string; mimeType?: string }>; isError: boolean } }).result;
            const { content, isError } = await take('cam_bot');
            expect(isError).toBe(false);
            expect(content.map((c) => c.type)).toEqual(['text', 'image']);
            expect(content[1]!.mimeType).toBe('image/jpeg');
            expect(Buffer.from(content[1]!.data!, 'base64').equals(Buffer.from(jpeg))).toBe(true);
            const tooOld = await take('old_bot');
            expect(tooOld.isError).toBe(true);
            expect(tooOld.content[0]!.text).toContain('update it in Studio');
            const off = await take('off_bot');
            expect(off.isError).toBe(true);
            expect(JSON.parse(off.content[0]!.text!).error).toBe('Pictures are turned off');
            for (const r of robots) r.ws.close();
        });
    });
});
