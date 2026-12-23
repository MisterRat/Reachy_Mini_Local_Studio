/**
 * MCP server in the Worker: the same tools as Reachy Mini Local Studio's MCP
 * server (names, parameters, behaviour), reaching robots through the relay's
 * command link. Standard Streamable HTTP at /mcp, stateless, JSON responses.
 * Sign-in: `Authorization: Bearer <MCP_TOKEN>`.
 */

import { bearer, json, robotTokenFor, safeEqual } from './auth';
import { VERSION, type Env } from './env';
import type { RobotVoice } from './hub';
import { b64 } from './hub';

export const EMOTIONS_DATASET = 'pollen-robotics/reachy-mini-emotions-library';
const PROTOCOL_VERSIONS = ['2025-11-25', '2025-06-18', '2025-03-26'];

const INSTRUCTIONS =
    'Control a Reachy Mini robot: a small expressive desktop robot with a head that looks '
    + 'around, a camera, two antennas, a rotating body and a speaker. Angles are in degrees. Head: roll tilts '
    + 'sideways (positive = right), pitch nods (positive = look down), yaw turns (positive = left). '
    + 'Call wake_up first if the robot is asleep. Use speak to talk out loud through the robot, '
    + 'and take_picture to see what is in front of it.';

const READ = { readOnlyHint: true, destructiveHint: false, openWorldHint: false };
const ACT = { readOnlyHint: false, destructiveHint: false, openWorldHint: false };

type Schema = Record<string, unknown>;
const num = (min: number, max: number, dflt?: number, exclusiveMin = false): Schema => ({
    type: 'number', ...(exclusiveMin ? { exclusiveMinimum: min } : { minimum: min }), maximum: max,
    ...(dflt !== undefined ? { default: dflt } : {}),
});
const robotParam: Schema = { anyOf: [{ type: 'string' }, { type: 'null' }], default: null };

interface Tool {
    name: string;
    description: string;
    annotations: typeof READ;
    properties: Record<string, Schema>;
    required?: string[];
    run: (args: Record<string, unknown>, ctx: ToolContext) => Promise<unknown>;
}

export const TOOLS: Tool[] = [
    {
        name: 'list_robots', description: 'List the robots this app knows, and which one is selected.',
        annotations: READ, properties: {},
        run: async (_a, c) => {
            const robots = await c.robots();
            const sel = c.defaultRobot(robots);
            return robots.map((r) => ({ name: r.name, online: true, selected: r.name === sel }));
        },
    },
    {
        name: 'robot_status', description: 'Whether the robot is reachable, and its daemon status.',
        annotations: READ, properties: { robot: robotParam },
        run: async (a, c) => {
            const name = await c.pick(a.robot);
            const r = await c.call(name, 'GET', 'daemon/status', undefined, true);
            if (r.status === 401) return { reachable: true, authorized: false, error: 'access token missing or wrong' };
            if (!r.ok) return { reachable: false, error: r.error };
            return { reachable: true, authorized: true, daemon: r.data };
        },
    },
    {
        name: 'get_pose', description: 'Current head orientation (degrees), antennas (degrees) and body rotation (degrees).',
        annotations: READ, properties: { robot: robotParam },
        run: async (a, c) => {
            const name = await c.pick(a.robot);
            const head = await c.data(name, 'GET', 'state/present_head_pose');
            const ants = await c.data(name, 'GET', 'state/present_antenna_joint_positions');
            const body = await c.data(name, 'GET', 'state/present_body_yaw');
            const deg = (v: unknown) => Math.round((Number(v) * 180 / Math.PI) * 10) / 10;
            const h = head as Record<string, unknown>;
            return {
                head: h && typeof h === 'object' ? { roll: deg(h.roll), pitch: deg(h.pitch), yaw: deg(h.yaw) } : head,
                antennas: Array.isArray(ants) ? { right: deg(ants[0]), left: deg(ants[1]) } : ants,
                body_yaw: typeof body === 'number' ? deg(body) : body,
            };
        },
    },
    {
        name: 'wake_up', description: 'Wake the robot up (motors on, head up).',
        annotations: ACT, properties: { robot: robotParam },
        run: async (a, c) => c.data(await c.pick(a.robot), 'POST', 'move/play/wake_up'),
    },
    {
        name: 'go_to_sleep', description: 'Put the robot to sleep (head down, motors relaxed).',
        annotations: ACT, properties: { robot: robotParam },
        run: async (a, c) => c.data(await c.pick(a.robot), 'POST', 'move/play/goto_sleep'),
    },
    {
        name: 'move_head', description: 'Turn the head smoothly to an orientation (degrees). 0,0,0 looks straight ahead.',
        annotations: ACT,
        properties: { roll: num(-30, 30, 0), pitch: num(-30, 30, 0), yaw: num(-60, 60, 0),
                      duration: num(0, 10, 1.0, true), robot: robotParam },
        run: async (a, c) => {
            const name = await c.pick(a.robot);
            const cur = await c.data(name, 'GET', 'state/present_head_pose') as Record<string, unknown>;
            const pose: Record<string, number> = {};
            for (const k of ['x', 'y', 'z']) pose[k] = Number(cur?.[k] ?? 0);
            Object.assign(pose, { roll: rad(a.roll), pitch: rad(a.pitch), yaw: rad(a.yaw) });
            return c.data(name, 'POST', 'move/goto',
                { head_pose: pose, duration: Number(a.duration ?? 1), interpolation: 'minjerk' });
        },
    },
    {
        name: 'move_antennas', description: 'Move the antennas (degrees, 0 = upright). Expressive: perk up when happy, droop when sad.',
        annotations: ACT,
        properties: { right: num(-180, 180), left: num(-180, 180), duration: num(0, 10, 0.6, true), robot: robotParam },
        required: ['right', 'left'],
        run: async (a, c) => c.data(await c.pick(a.robot), 'POST', 'move/goto',
            { antennas: [rad(a.right), rad(a.left)], duration: Number(a.duration ?? 0.6) }),
    },
    {
        name: 'turn_body', description: 'Rotate the whole body (degrees, positive = left).',
        annotations: ACT, properties: { yaw: num(-160, 160), duration: num(0, 10, 1.5, true), robot: robotParam },
        required: ['yaw'],
        run: async (a, c) => c.data(await c.pick(a.robot), 'POST', 'move/goto',
            { body_yaw: rad(a.yaw), duration: Number(a.duration ?? 1.5) }),
    },
    {
        name: 'list_emotions', description: 'Recorded expressive animations available on the robot.',
        annotations: READ, properties: { robot: robotParam },
        run: async (a, c) => c.data(await c.pick(a.robot), 'GET', `move/recorded-move-datasets/list/${EMOTIONS_DATASET}`),
    },
    {
        name: 'play_emotion', description: 'Play a recorded expressive animation (see list_emotions).',
        annotations: ACT, properties: { name: { type: 'string' }, robot: robotParam }, required: ['name'],
        run: async (a, c) => c.data(await c.pick(a.robot), 'POST',
            `move/play/recorded-move-dataset/${EMOTIONS_DATASET}/${encodeURIComponent(String(a.name))}`),
    },
    {
        name: 'stop_moves', description: 'Stop every running move.',
        annotations: ACT, properties: { robot: robotParam },
        run: async (a, c) => {
            const name = await c.pick(a.robot);
            const running = await c.data(name, 'GET', 'move/running') as Array<{ uuid: string }> | null;
            for (const m of running ?? []) await c.data(name, 'POST', 'move/stop', { uuid: m.uuid });
            return { ok: true, stopped: (running ?? []).length };
        },
    },
    {
        name: 'get_volume', description: 'Speaker volume (0-100).',
        annotations: READ, properties: { robot: robotParam },
        run: async (a, c) => c.data(await c.pick(a.robot), 'GET', 'volume/current'),
    },
    {
        name: 'set_volume', description: 'Set the speaker volume (0-100).',
        annotations: ACT, properties: { volume: { type: 'integer', minimum: 0, maximum: 100 }, robot: robotParam },
        required: ['volume'],
        run: async (a, c) => c.data(await c.pick(a.robot), 'POST', 'volume/set', { volume: Number(a.volume) }),
    },
    {
        name: 'speak', description: "Say something out loud through the robot's speaker (uses the app's text-to-speech server).",
        annotations: ACT,
        properties: { text: { type: 'string', minLength: 1, maxLength: 2000 }, robot: robotParam }, required: ['text'],
        run: async (a, c) => {
            const name = await c.pick(a.robot);
            const { audio, ext } = await c.tts(String(a.text), name);
            const file = `mcp_speech.${ext}`;
            const form = new FormData();
            form.append('file', new Blob([audio], { type: 'application/octet-stream' }), file);
            await c.data(name, 'POST', 'media/sounds/upload', form);
            await c.data(name, 'POST', 'media/play_sound', { file });
            return { ok: true, said: a.text };
        },
    },
    {
        name: 'take_picture',
        description: "Take a picture with the robot's camera and look at it. Shows what is in front of the robot right now. "
            + 'Turn the head or body first to look somewhere else: the picture is taken once the move is done. '
            + 'Use it whenever someone asks what you see, or shows you something.',
        annotations: READ, properties: { robot: robotParam },
        run: async (a, c) => new Picture(await c.photo(await c.pick(a.robot))),
    },
];

const rad = (v: unknown) => (Number(v ?? 0) * Math.PI) / 180;

/** The tool list as MCP `tools/list` returns it. */
export function toolList() {
    return TOOLS.map((t) => ({
        name: t.name,
        description: t.description,
        inputSchema: { type: 'object', properties: t.properties, ...(t.required ? { required: t.required } : {}) },
        annotations: t.annotations,
    }));
}

class ToolError extends Error {}

/** A tool result that is a JPEG (passed on to the AI app, never kept). */
class Picture {
    constructor(readonly jpeg: Uint8Array) {}

    content() {
        return [
            { type: 'text', text: JSON.stringify({ ok: true, picture: 'attached: what the robot sees right now' }) },
            { type: 'image', data: b64(this.jpeg), mimeType: 'image/jpeg' },
        ];
    }
}

interface CallResult { ok: boolean; status: number; data?: unknown; error?: string }

export class ToolContext {
    constructor(private env: Env, private hub: DurableObjectStub) {}

    async robots(): Promise<Array<{ name: string }>> {
        const r = await this.hub.fetch('https://hub/api/robots');
        return ((await r.json()) as { robots: Array<{ name: string }> }).robots;
    }

    defaultRobot(robots: Array<{ name: string }>): string | undefined {
        const want = this.env.DEFAULT_ROBOT?.trim();
        if (want && robots.some((r) => r.name.toLowerCase() === want.toLowerCase())) return want;
        return robots[0]?.name;
    }

    async pick(robot: unknown): Promise<string> {
        const robots = await this.robots();
        if (typeof robot === 'string' && robot.trim()) {
            const r = robots.find((x) => x.name.toLowerCase() === robot.trim().toLowerCase());
            if (!r) throw new ToolError(`No robot named ${JSON.stringify(robot)} is online. Online: `
                + (robots.map((x) => x.name).join(', ') || 'none'));
            return r.name;
        }
        const d = this.defaultRobot(robots);
        if (!d) throw new ToolError('No robot is connected to the relay.');
        return d;
    }

    private robotToken(name: string): string | undefined {
        return robotTokenFor(this.env, name);
    }

    private headers(name: string): Record<string, string> {
        const tok = this.robotToken(name);
        return tok ? { 'X-Reachy-Token': tok } : {};
    }

    async photo(name: string): Promise<Uint8Array> {
        const r = await this.hub.fetch(`https://hub/robots/${encodeURIComponent(name)}/api/camera/photo`,
            { headers: this.headers(name) });
        if (r.ok) return new Uint8Array(await r.arrayBuffer());
        const text = await r.text();
        if (r.status === 404) {
            throw new ToolError("This robot's software can't take pictures for AI apps yet: update it in Studio (Robots, Robot software).");
        }
        if (r.status === 401) throw new ToolError(`Robot ${name} refused the access token (ROBOT_TOKEN)`);
        let msg = text;
        try { msg = String((JSON.parse(text) as { detail?: unknown }).detail ?? text); } catch { /* keep text */ }
        // 403: pictures are turned off on the robot (it says where to turn them on).
        throw new ToolError(r.status === 403 ? msg : `Robot error ${r.status}: ${msg}`);
    }

    async call(name: string, method: string, path: string, body?: unknown, quiet = false): Promise<CallResult> {
        const headers = this.headers(name);
        let payload: BodyInit | undefined;
        if (body instanceof FormData) payload = body;
        else if (body !== undefined) {
            payload = JSON.stringify(body);
            headers['Content-Type'] = 'application/json';
        }
        const r = await this.hub.fetch(`https://hub/robots/${encodeURIComponent(name)}/api/${path}`,
            { method, headers, body: payload });
        const text = await r.text();
        let data: unknown = text;
        try { data = text ? JSON.parse(text) : null; } catch { /* keep text */ }
        if (!r.ok) {
            const msg = typeof data === 'object' && data && 'detail' in data ? String((data as { detail: unknown }).detail) : text;
            if (quiet) return { ok: false, status: r.status, error: msg };
            throw new ToolError(r.status === 401 ? `Robot ${name} refused the access token (ROBOT_TOKEN)` : `Robot error ${r.status}: ${msg}`);
        }
        return { ok: true, status: r.status, data };
    }

    async data(name: string, method: string, path: string, body?: unknown): Promise<unknown> {
        return (await this.call(name, method, path, body)).data;
    }

    /** The voice and speed Studio gave for this robot (its personality's), else the relay's own. */
    private async voice(name: string): Promise<RobotVoice> {
        const own = this.env.TTS_VOICE || 'alloy';
        const r = await this.hub.fetch('https://hub/speech');
        const { robots } = (await r.json()) as { robots: Record<string, RobotVoice> };
        const v = robots[name.toLowerCase()];
        return v ? { ...v, fallback: v.fallback || own } : { voice: own, fallback: own, speed: 1 };
    }

    async tts(text: string, name: string): Promise<{ audio: ArrayBuffer; ext: string }> {
        const base = this.env.TTS_URL?.replace(/\/+$/, '');
        if (!base) throw new ToolError("Text-to-speech isn't set up on the relay (TTS_URL).");
        const format = this.env.TTS_FORMAT || 'mp3';
        const { voice, fallback, speed } = await this.voice(name);
        const say = (v: string) => fetch(`${base}/audio/speech`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json',
                       ...(this.env.TTS_API_KEY ? { Authorization: `Bearer ${this.env.TTS_API_KEY}` } : {}) },
            body: JSON.stringify({ model: this.env.TTS_MODEL || 'tts-1', voice: v,
                                   input: text, response_format: format,
                                   ...(Math.abs(speed - 1) < 0.01 ? {} : { speed }) }),
        });
        let r = await say(voice);
        // A voice this server doesn't have: say it in the general one rather than not at all.
        if ([400, 404, 422].includes(r.status) && voice !== fallback) r = await say(fallback);
        if (!r.ok) throw new ToolError(`Text-to-speech failed: HTTP ${r.status}`);
        return { audio: await r.arrayBuffer(), ext: format === 'opus' ? 'ogg' : format };
    }
}

type RpcRequest = { jsonrpc?: string; id?: string | number | null; method?: string; params?: Record<string, unknown> };

async function rpc(m: RpcRequest, ctx: ToolContext): Promise<unknown | null> {
    const isNotification = m.id === undefined || m.id === null;
    const ok = (result: unknown) => ({ jsonrpc: '2.0', id: m.id, result });
    const err = (code: number, message: string) => ({ jsonrpc: '2.0', id: m.id ?? null, error: { code, message } });
    if (m.jsonrpc !== '2.0' || typeof m.method !== 'string') return err(-32600, 'Invalid request');
    if (isNotification) return null;
    switch (m.method) {
        case 'initialize': {
            const asked = String(m.params?.protocolVersion ?? '');
            return ok({
                protocolVersion: PROTOCOL_VERSIONS.includes(asked) ? asked : PROTOCOL_VERSIONS[0],
                capabilities: { tools: { listChanged: false } },
                serverInfo: { name: 'reachy-mini', title: 'Reachy Mini', version: VERSION },
                instructions: INSTRUCTIONS,
            });
        }
        case 'ping':
            return ok({});
        case 'tools/list':
            return ok({ tools: toolList() });
        case 'tools/call': {
            const name = String(m.params?.name ?? '');
            const tool = TOOLS.find((t) => t.name === name);
            if (!tool) return err(-32602, `Unknown tool: ${name}`);
            const args = (m.params?.arguments ?? {}) as Record<string, unknown>;
            const missing = (tool.required ?? []).filter((k) => args[k] === undefined);
            if (missing.length) return err(-32602, `Missing arguments: ${missing.join(', ')}`);
            try {
                const out = await tool.run(args, ctx);
                return ok({ content: out instanceof Picture ? out.content() : [{ type: 'text', text: JSON.stringify(out) }], isError: false });
            } catch (e) {
                const msg = e instanceof Error ? e.message : String(e);
                return ok({ content: [{ type: 'text', text: JSON.stringify({ ok: false, error: msg }) }], isError: true });
            }
        }
        default:
            return err(-32601, `Method not found: ${m.method}`);
    }
}

export async function handleMcp(req: Request, env: Env, hub: DurableObjectStub): Promise<Response> {
    if (!env.MCP_TOKEN) return json({ error: 'MCP is not set up on this relay (MCP_TOKEN)' }, 404);
    const tok = bearer(req);
    if (!tok || !safeEqual(tok, env.MCP_TOKEN)) {
        const error = tok ? 'invalid_token' : 'invalid_request';
        return json({ error }, 401, { 'WWW-Authenticate': `Bearer realm="reachy-mini-mcp", error="${error}"` });
    }
    if (req.method !== 'POST') return json({ error: 'Use POST (Streamable HTTP, no server stream)' }, 405, { Allow: 'POST' });
    let body: unknown;
    try {
        body = await req.json();
    } catch {
        return json({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' } }, 400);
    }
    const ctx = new ToolContext(env, hub);
    if (Array.isArray(body)) {
        const out = (await Promise.all(body.map((m) => rpc(m as RpcRequest, ctx)))).filter((x) => x !== null);
        return out.length ? json(out) : new Response(null, { status: 202 });
    }
    const out = await rpc(body as RpcRequest, ctx);
    return out === null ? new Response(null, { status: 202 }) : json(out);
}
