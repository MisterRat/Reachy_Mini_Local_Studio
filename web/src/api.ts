/** Calls to the Studio backend (same origin, session cookie). */

export class ApiError extends Error {
    constructor(public status: number, message: string) {
        super(message);
    }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const res = await fetch(path, { credentials: 'same-origin', ...init });
    if (!res.ok) {
        let detail = res.statusText;
        try {
            const body = await res.json();
            detail = typeof body.detail === 'string' ? body.detail
                : body.detail ? JSON.stringify(body.detail) : body.error ?? detail;
        } catch { /* not JSON */ }
        throw new ApiError(res.status, detail);
    }
    const type = res.headers.get('content-type') ?? '';
    return (type.includes('application/json') ? res.json() : res.blob()) as Promise<T>;
}

const json = (body: unknown): RequestInit => ({
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
});

export interface StudioConfig {
    robot: { host: string; signalingPort: number; token: string | null };
    llm: { enabled: boolean; model: string };
    stt: { enabled: boolean };
    tts: { enabled: boolean; voice: string };
    systemPrompt: string;
}

export interface ChatMessage {
    role: 'system' | 'user' | 'assistant' | 'tool';
    content: string | null | Array<
        | { type: 'text'; text: string }
        | { type: 'image_url'; image_url: { url: string } }
    >;
    tool_calls?: ToolCall[];
    tool_call_id?: string;
    name?: string;
}

export interface ToolCall {
    id: string;
    type: 'function';
    function: { name: string; arguments: string };
}

export interface ToolSpec {
    type: 'function';
    function: { name: string; description: string; parameters: Record<string, unknown> };
}

export const api = {
    session: () => request<{ authenticated: boolean; auth_required: boolean }>('/api/session'),
    login: (token: string) => request<{ ok: boolean }>('/api/login', json({ token })),
    logout: () => request<{ ok: boolean }>('/api/logout', { method: 'POST' }),
    config: () => request<StudioConfig>('/api/config'),
    models: () => request<{ data?: Array<{ id: string }> }>('/api/models'),
    chat: (body: { model?: string; messages: ChatMessage[]; tools?: ToolSpec[] }) =>
        request<{ choices: Array<{ message: ChatMessage; finish_reason?: string }> }>(
            '/api/chat', json(body)),
    stt: (audio: Blob, filename: string) => {
        const form = new FormData();
        form.append('file', audio, filename);
        return request<{ text: string }>('/api/stt', { method: 'POST', body: form });
    },
    tts: (input: string, voice?: string) => request<Blob>('/api/tts', json({ input, voice })),
    robot: <T>(path: string) => request<T>(`/api/robot/${path}`),
};
