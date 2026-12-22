/** Token checks. Every comparison is constant-time. */

const enc = new TextEncoder();

export function safeEqual(a: string, b: string): boolean {
    const x = enc.encode(a);
    const y = enc.encode(b);
    // Compare against itself when lengths differ so timing doesn't leak the length match.
    const other = x.length === y.length ? y : x;
    let diff = x.length === y.length ? 0 : 1;
    for (let i = 0; i < x.length; i++) diff |= x[i]! ^ other[i]!;
    return diff === 0;
}

/** `Authorization: Bearer <token>` (the only form accepted; never the query string). */
export function bearer(req: Request): string | null {
    const h = req.headers.get('Authorization') ?? '';
    const m = /^Bearer\s+(.+)$/i.exec(h.trim());
    return m ? m[1]!.trim() : null;
}

/**
 * A relay token is `<RELAY_KEY>` or `<RELAY_KEY>.<device id>`. Each device
 * (robot, Studio window...) uses its own suffix: like Hugging Face's relay,
 * the relay keeps one peer per token, so two devices must not share one.
 */
export function relayTokenOk(token: string | null, key: string | undefined): boolean {
    if (!token || !key) return false;
    const dot = token.indexOf('.', key.length);
    const base = dot === key.length ? token.slice(0, dot) : token;
    if (dot === key.length && token.length - dot - 1 > 128) return false;
    return safeEqual(base, key);
}

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
    return new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json', ...headers },
    });
}

/** Same body shape as the FastAPI errors Hugging Face's relay returns (clients match on `detail`). */
export const detail = (status: number, text: string, headers: Record<string, string> = {}) =>
    json({ detail: text }, status, headers);

/** The robot's access token the relay keeps (ROBOT_TOKENS by name, else ROBOT_TOKEN). */
export function robotTokenFor(env: { ROBOT_TOKEN?: string; ROBOT_TOKENS?: string }, name: string): string | undefined {
    if (env.ROBOT_TOKENS) {
        try {
            const map = JSON.parse(env.ROBOT_TOKENS) as Record<string, string>;
            const hit = Object.entries(map).find(([k]) => k.toLowerCase() === name.toLowerCase());
            if (hit) return hit[1];
        } catch { /* fall back to ROBOT_TOKEN */ }
    }
    return env.ROBOT_TOKEN || undefined;
}
