import { spawn, type ChildProcess } from 'node:child_process';
import { createServer } from 'node:net';

export const RELAY_KEY = 'test-relay-key';
export const MCP_TOKEN = 'test-mcp-token';
export const ROBOT_TOKEN = 'test-robot-token';

export async function freePort(): Promise<number> {
    return new Promise((resolve) => {
        const s = createServer();
        s.listen(0, '127.0.0.1', () => {
            const port = (s.address() as { port: number }).port;
            s.close(() => resolve(port));
        });
    });
}

export interface DevWorker { url: string; stop: () => void; proc: ChildProcess }

/** Run the Worker locally with `wrangler dev` (workerd, like production). */
export async function startWorker(vars: Record<string, string> = {}): Promise<DevWorker> {
    const port = await freePort();
    const all = { RELAY_KEY, MCP_TOKEN, ROBOT_TOKEN, SSE_GRACE_SECONDS: '2', PRODUCER_LEASE_SECONDS: '4', ...vars };
    const args = ['wrangler', 'dev', '--port', String(port), '--ip', '127.0.0.1', '--local',
                  '--show-interactive-dev-session=false', '--log-level', 'warn'];
    for (const [k, v] of Object.entries(all)) args.push('--var', `${k}:${v}`);
    const env = { ...process.env, WRANGLER_SEND_METRICS: 'false', NO_PROXY: '*', no_proxy: '*' };
    delete env.HTTPS_PROXY; delete env.https_proxy; delete env.HTTP_PROXY; delete env.http_proxy;
    const proc = spawn('npx', args, { cwd: new URL('..', import.meta.url).pathname, env, stdio: 'pipe' });
    let log = '';
    proc.stdout!.on('data', (d) => { log += d; });
    proc.stderr!.on('data', (d) => { log += d; });
    const url = `http://127.0.0.1:${port}`;
    for (let i = 0; i < 150; i++) {
        try {
            const r = await fetch(`${url}/health`);
            if (r.ok) return { url, proc, stop: () => proc.kill('SIGTERM') };
        } catch { /* not up yet */ }
        await new Promise((r) => setTimeout(r, 200));
    }
    proc.kill('SIGKILL');
    throw new Error(`wrangler dev did not start:\n${log}`);
}

/** A minimal SSE client like the robot's: reads `data:` lines into a queue. */
export class Sse {
    messages: Array<Record<string, unknown>> = [];
    private waiters: Array<() => void> = [];
    private ctrl = new AbortController();
    status = 0;
    closed = false;

    static async open(base: string, token: string): Promise<Sse> {
        const s = new Sse();
        const r = await fetch(`${base}/events`, { headers: { Authorization: `Bearer ${token}` }, signal: s.ctrl.signal });
        s.status = r.status;
        if (!r.ok || !r.body) return s;
        void s.read(r.body);
        return s;
    }

    private async read(body: ReadableStream<Uint8Array>) {
        const dec = new TextDecoder();
        let buf = '';
        try {
            for await (const chunk of body as unknown as AsyncIterable<Uint8Array>) {
                buf += dec.decode(chunk, { stream: true });
                let i;
                while ((i = buf.indexOf('\n')) >= 0) {
                    const line = buf.slice(0, i).trim();
                    buf = buf.slice(i + 1);
                    if (line.startsWith('data:') && line.length > 5) {
                        this.messages.push(JSON.parse(line.slice(5).trim()));
                        this.waiters.splice(0).forEach((w) => w());
                    }
                }
            }
        } catch { /* aborted */ }
        this.closed = true;
        this.waiters.splice(0).forEach((w) => w());
    }

    /** Wait for (and remove) the first message matching `pred`. */
    async next(pred: (m: Record<string, unknown>) => boolean = () => true, ms = 5000) {
        const deadline = Date.now() + ms;
        for (;;) {
            const i = this.messages.findIndex(pred);
            if (i >= 0) return this.messages.splice(i, 1)[0]!;
            if (this.closed || Date.now() > deadline) throw new Error(`no matching message; have ${JSON.stringify(this.messages)}`);
            await new Promise<void>((r) => {
                this.waiters.push(r);
                setTimeout(r, Math.max(10, deadline - Date.now()));
            });
        }
    }

    close() { this.ctrl.abort(); }
}

export async function send(base: string, token: string, body: unknown) {
    const r = await fetch(`${base}/send`, {
        method: 'POST', headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    });
    return { status: r.status, body: await r.json() as Record<string, unknown> };
}

export const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
