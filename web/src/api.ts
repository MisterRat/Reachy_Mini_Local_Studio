/** Calls to the Studio backend (same origin, session cookie). */

import { setLan } from './lan.js';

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

/**
 * The same, for a task's progress: Studio's server restarts for a moment when its port or
 * "Let phones and other computers open Studio" changes. The task goes on meanwhile, so ask again.
 */
async function patient<T>(path: string, forMs = 30000): Promise<T> {
    const end = Date.now() + forMs;
    for (;;) {
        try {
            return await request<T>(path);
        } catch (e) {
            if (e instanceof ApiError || Date.now() > end) throw e; // it answered, or it's really gone
            await new Promise((r) => setTimeout(r, 1000));
        }
    }
}

const json = (body: unknown, method = 'POST'): RequestInit => ({
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
});

export interface StudioConfig {
    /** "Disable automatic connections" is on: connect only when asked. */
    manualConnections?: boolean;
    robot: {
        id: string; name: string; host: string; signalingPort: number; token: string | null;
        connection: 'local' | 'relay';
        /** Set up on the home network but not reachable there: reached through the relay. */
        away?: boolean;
        relay: { url: string | null; token: string | null; robotName: string; mode: string } | null;
        /** Its robot software / conversation app, last time Studio looked ("" = not checked yet). */
        softwareRef?: string; conversationRelease?: string;
    } | null;
    /** What this Studio installs on robots. */
    versions?: { software: string; conversation: string };
    llm: { enabled: boolean; model: string; /** Models that can't see pictures. */ textOnly?: string[] };
    stt: { enabled: boolean };
    tts: { enabled: boolean; voice: string; speed: number };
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

/** "Let AI apps take pictures", and how it stands on each robot. */
export interface Pictures {
    allowed: boolean;
    robots: Array<{ name: string;
        result: 'same' | 'changed' | 'differs' | 'needs_update' | 'needs_backup' | 'unreachable' | 'failed' }>;
}

export const api = {
    session: () => request<{ authenticated: boolean; auth_required: boolean }>('/api/session'),
    login: (token: string) => request<{ ok: boolean }>('/api/login', json({ token })),
    logout: () => request<{ ok: boolean }>('/api/logout', { method: 'POST' }),
    config: async () => {
        const c = await request<StudioConfig>('/api/config');
        setLan('active', c.robot?.connection === 'relay', c.robot?.connection === 'relay' && !c.robot.away);
        return c;
    },
    /** What the robot itself says is installed, asked through the relay. "" = it can't tell; older robot software: null. */
    installed: () => request<{ software: string; conversation: string }>('/api/robot/daemon/installed').catch(() => null),
    models: () => request<{ data?: Array<{ id: string }> }>('/api/models'),
    /** Forget that a model couldn't see: pictures are tried again. */
    picturesAgain: (model: string) => request<{ textOnly: string[] }>('/api/models/pictures', json({ model })),
    voices: () => request<{ voices: string[]; error: string | null }>('/api/voices'),
    modelsLookup: (base_url: string, api_key: string) =>
        request<{ models: string[]; error: string | null }>('/api/models/lookup', json({ base_url, api_key })),
    chat: (body: { model?: string; messages: ChatMessage[]; tools?: ToolSpec[] }) =>
        request<{ choices: Array<{ message: ChatMessage; finish_reason?: string }>;
            /** The model takes no pictures / this answer was made without the picture. */
            textOnly?: boolean; pictureSkipped?: boolean }>(
            '/api/chat', json(body)),
    stt: (audio: Blob, filename: string) => {
        const form = new FormData();
        form.append('file', audio, filename);
        return request<{ text: string }>('/api/stt', { method: 'POST', body: form });
    },
    tts: (input: string, voice?: string, speed?: number) => request<Blob>('/api/tts', json({ input, voice, speed })),
    robot: <T>(path: string, body?: unknown) =>
        request<T>(`/api/robot/${path}`, body === undefined ? {} : json(body)),
    /** Any method on the robot's API, through Studio. */
    robotCall: <T>(method: 'GET' | 'POST' | 'PUT' | 'DELETE', path: string, body?: unknown) =>
        request<T>(`/api/robot/${path}`, body === undefined ? { method } : json(body, method)),
    robotUpload: <T>(path: string, file: File) => {
        const form = new FormData();
        form.append('file', file, file.name);
        return request<T>(`/api/robot/${path}`, { method: 'POST', body: form });
    },
    /** Face work for the robot: a JPEG photo in, boxes and faceprints out. */
    analyzeFaces: (jpeg: Blob) => request<{ faces: Array<{ box: number[]; faceprint: number[] }> }>(
        '/api/faces/analyze', { method: 'POST', headers: { 'Content-Type': 'image/jpeg' }, body: jpeg }),
    privacyLocal: () => request<{ items: KeptItem[]; keep_logs_h: number }>('/api/privacy/local'),
    privacyLog: (name: 'studio' | 'jobs', grep = '') =>
        request<{ lines: string[] }>(`/api/privacy/log/${name}?grep=${encodeURIComponent(grep)}`),
    bookOpen: (file: File) => {
        const form = new FormData();
        form.append('file', file, file.name);
        return request<BookPreview>('/api/books/open', { method: 'POST', body: form });
    },
    calibre: (q = '', library = '', offset = 0) =>
        request<CalibreView>(`/api/books/calibre?${new URLSearchParams({ q, library, offset: String(offset) })}`),
    calibreSet: (body: { url: string; user: string; password?: string }) => request<{ ok: boolean }>('/api/books/calibre', json(body)),
    calibreOpen: (id: number, library: string) => request<BookPreview>('/api/books/calibre', json({ open: id, library })),
    calendars: (change?: { name: string; url: string } | { remove: string }) =>
        request<{ calendars: Calendar[] }>('/api/calendars', change && json(change)),
    privacyDelete: (id: string) => request<{ ok: boolean }>('/api/privacy/local/delete', json({ id })),
    /** The personalities' pictures, as SVG text, by name. */
    personalityIcons: (robotId: string, body: Record<string, unknown>) =>
        request<{ icons: Record<string, string> }>(`/api/robots/${encodeURIComponent(robotId)}/personality-icons`, json(body)),
    /** The personalities (Studio's master copy; the robot's copy brought in line first). */
    personalities: <T>(robotId: string, body: Record<string, unknown>) =>
        request<T>(`/api/robots/${encodeURIComponent(robotId)}/personalities`, json(body)),
    lookForRobot: (robotId: string) =>
        request<{ viaRelay: boolean }>(`/api/robots/${encodeURIComponent(robotId)}/look`, json({})),
    syncRobotSettings: (robotId: string) => request<{ taken: string[]; changed: string[]; differs: string[];
        missing: string[]; needsBackup: boolean }>(`/api/robots/${encodeURIComponent(robotId)}/settings/sync`, json({})),
    keepAppSettings: (robotId: string, body: Record<string, unknown>) =>
        request<{ kept: boolean }>(`/api/robots/${encodeURIComponent(robotId)}/app-settings/keep`, json(body)),
    privacyRobot: (robotId: string, body: Record<string, unknown>) =>
        request<RobotKept & { lines?: string[] }>(`/api/robots/${encodeURIComponent(robotId)}/privacy`, json(body)),
    health: (id: string) => request<RobotHealth>(`/api/robots/${id}/health`),
    renameRobot: (id: string, name: string) => request<{ name: string }>(`/api/robots/${id}/name`, json({ name }, 'PUT')),

    robots: () => request<{ robots: Robot[]; active: string | null }>('/api/robots'),
    addRobot: (r: Partial<Robot> & { host: string; token?: string }) => request<Robot>('/api/robots', json(r)),
    updateRobot: (id: string, r: Partial<Robot> & { token?: string | null }) =>
        request<Robot>(`/api/robots/${id}`, json(r, 'PUT')),
    removeRobot: (id: string) => request<{ ok: boolean }>(`/api/robots/${id}`, { method: 'DELETE' }),
    selectRobot: (id: string) => request<{ ok: boolean }>(`/api/robots/${id}/select`, json({})),
    trustAgain: (id: string) => request<Robot>(`/api/robots/${id}/trust-again`, json({})),
    places: (country: string, q: string) =>
        request<{ places: Place[] }>(`/api/places?country=${encodeURIComponent(country)}&q=${encodeURIComponent(q)}`),
    robotStatus: (id: string) => request<RobotStatus>(`/api/robots/${id}/status`),
    robotToken: (id: string) => request<{ token: string | null }>(`/api/robots/${id}/token`),
    discover: (hotspotOnly = false) =>
        request<{ found: Found[]; hotspot: Hotspot }>('/api/discover', json({ scan: true, hotspotOnly })),
    daemon: (id: string, body: Record<string, unknown>) =>
        request<{ job: string }>(`/api/robots/${id}/daemon`, json(body)),
    idle: (id: string) => request<IdleInfo>(`/api/robots/${id}/idle`),
    saveIdle: (id: string, b: Partial<IdleSettings>) => request<IdleInfo>(`/api/robots/${id}/idle`, json(b, 'PUT')),
    job: (id: string, since: number) => patient<Job>(`/api/jobs/${id}?since=${since}`),
    currentJob: () => request<{ job: Job | null }>('/api/jobs/current'),
    conversation: (id: string) => request<ConversationState>(`/api/robots/${id}/conversation`),
    conversationDo: (id: string, what: 'start' | 'stop' | 'wake' | 'privacy', body: Record<string, unknown> = {}) =>
        request<ConversationState>(`/api/robots/${id}/conversation/${what}`, json(body)),
    pickFolder: (start: string) =>
        request<{ supported: boolean; path: string | null }>('/api/pick-folder', json({ start })),
    backups: (id: string) => request<BackupList>(`/api/robots/${id}/backups`),
    robotWifi: (id: string, body: Record<string, unknown>) => request<WifiNow>(`/api/robots/${id}/wifi`, json(body)),
    deleteBackup: (id: string, name: string) =>
        request<{ ok: boolean }>(`/api/robots/${id}/backups/${encodeURIComponent(name)}`, { method: 'DELETE' }),

    settings: () => request<Settings>('/api/settings'),
    view: () => request<{ view: Record<string, string> }>('/api/view'),
    saveView: (v: Record<string, string>) => request<{ view: Record<string, string> }>('/api/view', json(v, 'PUT')),
    pictures: () => request<Pictures>('/api/mcp/pictures'),
    allowPictures: (allowed: boolean) => request<Pictures>('/api/mcp/pictures', json({ allowed }, 'PUT')),
    saveSettings: (s: Record<string, unknown>) => request<Settings>('/api/settings', json(s, 'PUT')),
    testAi: (part: 'llm' | 'voice') => request<{
        checks: Array<{ name: string; ok: boolean | null; detail: string }>;
        audio: string | null; audioType: string;
    }>(`/api/test-ai?part=${part}`, { method: 'POST' }),
    secret: (key: string) => request<{ value: string | null }>(`/api/settings/secret/${key}`),
    newSecret: (key: string) => request<{ value: string }>(`/api/settings/secret/${key}/regenerate`, json({})),
    oauth: () => request<OAuthInfo>('/api/mcp/oauth'),
    oauthSignOut: () => request<{ ok: boolean }>('/api/mcp/oauth/signout-all', json({})),
    app: () => request<AppInfo>('/api/app'),
    remoteCheck: () => request<{ ok: boolean; version: string; turn: boolean; mcp: boolean }>('/api/remote/check', json({})),
    remoteRobots: () => request<{ robots: Array<{ name: string; busy: boolean; activeApp: string | null; commands: boolean }>; mode: string }>('/api/remote/robots'),
    cloudflareSetup: (b: { apiToken: string; accountId: string; shareTts: boolean }) =>
        request<{ job: string }>('/api/remote/cloudflare', json(b)),
    checkUpdate: () => request<UpdateInfo>('/api/app/check-update', json({})),
};

export interface RobotHealth {
    reachable: boolean; error: string | null; detail?: string;
    /** Recent faults per motor (body_rotation, stewart_1..6, right_antenna, left_antenna). */
    motors: Record<string, string[]>;
    /** False when the robot's log couldn't be read (older robot software, or through the relay). */
    log: boolean;
}

export interface ConversationState {
    app: string; release: string; settingsPage: string; reachable: boolean; detail?: string;
    running?: { name: string | null; state: string | null } | null;
    wakeApp?: string | null;
}
export interface ConversationSettings {
    voiceUrl: string; voiceMode?: string; voiceSource?: 'builtin' | 'server'; facesEnabled?: boolean; nameMode: boolean; nameListener: boolean; name: string; followUpSeconds: string;
    searchUrl: string; weatherUrl: string; weatherLocation: string; timezone: string;
    speakFirst: boolean; quietHours: string;
    weatherPlace: string; weatherUnits: string; weatherGeocodingUrl: string;
    briefing: boolean; followUps: boolean; activities: boolean; householdOnly: string; newsFeeds: string;
}
export interface RobotBook { id: string; title: string; author: string; series: string; bytes: number; chapters: number; chapter: number; read_at: number }
export interface BookPreview { id: string; title: string; author: string; series: string; minutes: number; chapters: string[]; start: string; middle: string }
export interface CalibreBook { id: number; title: string; author: string; series: string; format: string | null; formats: string[] }
export interface CalibreView {
    url: string; user: string; passwordSet: boolean; error?: string;
    libraries?: Record<string, string>; library?: string; total?: number; books?: CalibreBook[];
}
export interface Calendar { id: string; name: string; host: string }
export interface Place { name: string; label: string; location: string }
export interface Robot {
    id: string; name: string; host: string; apiPort: number; signalingPort: number;
    tokenSet: boolean; active: boolean; connection: 'local' | 'relay'; relayName: string; viaRelay?: boolean;
    /** SSH: a password of its own is saved here; its identity is remembered; it still has Pollen's default password. */
    sshSaved: boolean; sshKnown: boolean; sshDefault: boolean;
}
export interface RobotStatus {
    reachable: boolean; authorized?: boolean; error?: string;
    daemon?: { state?: string; version?: string; [k: string]: unknown };
}
export interface IdleSettings {
    enabled: boolean; breathing: boolean; look_around: boolean; antennas: boolean;
    /** Dances and other non-feeling moves now and then (newer robot software only). */
    moves?: boolean;
    pace: 'calm' | 'normal' | 'lively'; start_after_s: number; time_limit_min: number;
}
export interface IdleInfo {
    supported: boolean; reachable: boolean; detail?: string;
    settings?: IdleSettings; status?: { state: string; reason: string };
}
export interface Found {
    host: string; name: string; api_port: number; access: 'open' | 'token' | 'unknown';
    version: string | null; via: string; known: boolean;
    /** Which of Studio's robots it is; every robot has the same address on its own hotspot. */
    knownId: string | null; hotspot: boolean;
}
/** The robot's own hotspot. inRange: whether this computer's Wi-Fi sees one; null: it can't tell. */
export interface Hotspot { ssid: string; password: string; inRange: boolean | null }
export interface Backup {
    name: string; created: string | null; verified: boolean; bytes: number | null; files: number | null;
    software: string | null; hostname: string | null; folder: string;
}
export interface WifiStatus {
    network: string; hotspot?: boolean; powerSave: boolean; setting: string; driver: boolean | null;
    signal: number | null; channel: string | null; frequency: string | null;
}
export interface WifiNetwork { ssid: string; channel: string; band: string; signal: number; security: string; inUse: boolean }
export interface WifiNow { supported: boolean; detail?: string; busy?: boolean; wifi?: WifiStatus; networks?: WifiNetwork[] }
export interface BackupList { backups: Backup[]; verified: boolean; folder: string; root: string; required: boolean }
export interface Job {
    id: string; title: string; state: 'running' | 'done' | 'failed'; lines: string[]; next: number;
    result: Record<string, unknown> | null; error: string | null;
    robot?: string | null; action?: string | null; started?: number;
}
export type Settings = Record<string, unknown> & { secretsSet: Record<string, boolean> };
export interface OAuthInfo {
    enabled: boolean; problem: string | null; url: string | null;
    clients: Array<{ client_id: string; name: string }>;
}
export interface UpdateInfo { ok?: boolean; current?: string; latest?: string; available?: boolean; beta?: boolean; url?: string; error?: string; note?: string }
export interface AppInfo {
    version: string; platform: string; secretStore: string; lanAddresses: string[];
    settingsFolder: string; update: UpdateInfo | null;
    mcp: { running: boolean; port?: number; path?: string; scheme?: string; error?: string | null;
           oauth?: boolean; oauthProblem?: string | null };
}

export interface KeptItem {
    id: string; name: string; what: string; bytes: number; kept: string; deletable: boolean; personal: boolean;
    path?: string; count?: number; view?: string[];
}
export interface RobotKept { items: KeptItem[]; log: { size: string; limited: boolean; oldest: string } }
