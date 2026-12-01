import { ReachyMini, degToRad, localSignalingUrl, rpyToMatrix } from '@pollen-robotics/reachy-mini-sdk';

import { Agent, DEFAULT_SYSTEM_PROMPT } from './agent.js';
import { ApiError, api, type StudioConfig } from './api.js';
import { EMOTIONS_DATASET, type ToolContext } from './tools.js';
import { Voice } from './voice.js';

const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;
const store = {
    get: (k: string) => { try { return localStorage.getItem(`studio.${k}`); } catch { return null; } },
    set: (k: string, v: string) => { try { localStorage.setItem(`studio.${k}`, v); } catch { /* ignore */ } },
};

let config: StudioConfig;
let robot: ReachyMini | null = null;
let emotions: string[] = [];
const voice = new Voice();
const video = $<HTMLVideoElement>('video');

// ------------------------------------------------------------------ transcript

function addMessage(kind: 'user' | 'assistant' | 'tool' | 'error' | 'pending', text: string): HTMLElement {
    const el = document.createElement('div');
    el.className = `msg ${kind}`;
    el.textContent = text;
    const t = $('transcript');
    t.appendChild(el);
    t.scrollTop = t.scrollHeight;
    return el;
}

function setStatus(text: string, kind: '' | 'ok' | 'busy' | 'err' = '') {
    const el = $('robot-status');
    el.textContent = text;
    el.className = `pill ${kind}`;
}

// ------------------------------------------------------------------ camera

function snapshot(): string | null {
    if (!video.videoWidth) return null;
    const scale = Math.min(1, 768 / video.videoWidth);
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    canvas.getContext('2d')!.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.8);
}

// ------------------------------------------------------------------ robot

let connectGeneration = 0;

async function connect() {
    const host = $<HTMLInputElement>('robot-host').value.trim() || config.robot.host;
    store.set('robotHost', host);
    const generation = ++connectGeneration;
    robot?.disconnect();
    const url = localSignalingUrl(host, config.robot.signalingPort);
    const r = new ReachyMini({
        signalingUrl: url,
        appName: 'reachy_mini_local_studio',
        ...(config.robot.token ? { token: config.robot.token } : {}),
    });
    robot = r;
    // Events from a connection that was replaced since must not touch the UI.
    const current = () => generation === connectGeneration;
    r.attachVideo(video);
    r.addEventListener('disconnected', () => { if (current()) setStatus('Disconnected', 'err'); });
    r.addEventListener('sessionStopped', () => { if (current()) setStatus('Session ended', 'err'); });
    r.addEventListener('sessionReconnecting', () => { if (current()) setStatus('Reconnecting…', 'busy'); });
    r.addEventListener('streaming', () => {
        if (!current()) return;
        setStatus('Connected', 'ok');
        void voice.attach(r);
    });
    setStatus('Connecting…', 'busy');
    try {
        await r.autoConnect();
        if (!current()) return;
        setStatus('Connected', 'ok');
        await voice.attach(r);
        void loadEmotions();
    } catch (e) {
        if (!current()) return;
        setStatus('Not connected', 'err');
        addMessage('error', `Could not connect to the robot at ${url}: ${(e as Error).message}`);
    }
}

async function loadEmotions() {
    try {
        const list = await api.robot<string[]>(`move/recorded-move-datasets/list/${EMOTIONS_DATASET}`);
        emotions = Array.isArray(list) ? list.filter((x) => typeof x === 'string') : [];
    } catch {
        emotions = []; // dataset not on the robot: the tool is simply not offered
    }
}

function manualPose() {
    if (!robot) return;
    const v = (axis: string) => Number(document.querySelector<HTMLInputElement>(`[data-axis="${axis}"]`)!.value);
    robot.setTarget({
        head: rpyToMatrix(v('roll'), v('pitch'), v('yaw')).flat(),
        antennas: [degToRad(v('antR')), degToRad(v('antL'))],
        body_yaw: degToRad(v('body')),
    });
}

// ------------------------------------------------------------------ conversation

const toolCtx: ToolContext = {
    get robot() {
        if (!robot) throw new Error('not connected to the robot');
        return robot;
    },
    snapshot,
    emotions: () => emotions,
};
let agent: Agent;
let busy = false;

async function converse(text: string) {
    text = text.trim();
    if (!text || busy) return;
    if (!config.llm.enabled) {
        addMessage('error', 'No language model configured (set LLM_BASE_URL on the server).');
        return;
    }
    busy = true;
    $<HTMLButtonElement>('send').disabled = true;
    addMessage('user', text);
    const pending = addMessage('pending', 'Thinking…');
    try {
        const reply = await agent.send(text, {
            onToolCall: (name, args) => {
                pending.before(Object.assign(document.createElement('div'), {
                    className: 'msg tool',
                    textContent: `${name}(${args && args !== '{}' ? args : ''})`,
                }));
            },
        });
        pending.remove();
        if (reply) {
            addMessage('assistant', reply);
            if ($<HTMLInputElement>('opt-speak').checked && config.tts.enabled && robot?.state === 'streaming') {
                await voice.speak(reply).catch((e) => addMessage('error', `Speech failed: ${(e as Error).message}`));
            }
        }
    } catch (e) {
        pending.remove();
        addMessage('error', e instanceof ApiError ? `Model error (${e.status}): ${e.message}` : String(e));
    } finally {
        busy = false;
        $<HTMLButtonElement>('send').disabled = false;
    }
}

async function startTalking() {
    if (!robot || robot.state !== 'streaming') {
        addMessage('error', 'Connect to the robot first.');
        return;
    }
    if (!config.stt.enabled) {
        addMessage('error', 'No speech-to-text configured (set STT_BASE_URL on the server).');
        return;
    }
    try {
        voice.startListening(robot);
        $('talk').classList.add('recording');
        $('talk').textContent = 'Listening… release to send';
    } catch (e) {
        addMessage('error', String((e as Error).message));
    }
}

async function stopTalking() {
    if (!voice.listening) return;
    $('talk').classList.remove('recording');
    $('talk').textContent = 'Hold to talk';
    try {
        const text = await voice.stopListening();
        if (text) await converse(text);
    } catch (e) {
        addMessage('error', `Speech recognition failed: ${(e as Error).message}`);
    }
}

// ------------------------------------------------------------------ boot

async function loadModels() {
    const select = $<HTMLSelectElement>('model');
    select.innerHTML = '';
    const preferred = store.get('model') || config.llm.model;
    let ids: string[] = [];
    try {
        ids = ((await api.models()).data ?? []).map((m) => m.id).sort();
    } catch { /* list unavailable: fall back to the configured model */ }
    if (preferred && !ids.includes(preferred)) ids.unshift(preferred);
    for (const id of ids) select.add(new Option(id, id, false, id === preferred));
    agent.model = select.value;
    select.onchange = () => { agent.model = select.value; store.set('model', select.value); };
}

async function start() {
    config = await api.config();
    $<HTMLInputElement>('robot-host').value = store.get('robotHost') || config.robot.host;
    const prompt = store.get('systemPrompt') || config.systemPrompt || DEFAULT_SYSTEM_PROMPT;
    agent = new Agent(toolCtx, prompt);
    $<HTMLInputElement>('opt-monitor').checked = store.get('monitor') === '1';
    voice.monitor = $<HTMLInputElement>('opt-monitor').checked;
    if (!config.tts.enabled) $<HTMLInputElement>('opt-speak').checked = false;
    if (!config.stt.enabled) $<HTMLButtonElement>('talk').disabled = true;
    await loadModels();
    void connect();
}

async function boot() {
    const session = await api.session();
    if (session.authenticated) {
        await start();
        return;
    }
    $('login').classList.remove('hidden');
    $('login-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        try {
            await api.login($<HTMLInputElement>('login-token').value);
            $('login').classList.add('hidden');
            await start();
        } catch {
            $('login-error').textContent = 'Wrong token.';
        }
    });
}

$('connect').onclick = () => void connect();
$('disconnect').onclick = () => { connectGeneration++; robot?.disconnect(); setStatus('Not connected'); };
$('wake').onclick = () => void robot?.wakeUp().catch((e) => addMessage('error', String(e)));
$('sleep').onclick = () => void robot?.gotoSleep().catch((e) => addMessage('error', String(e)));
$('stop').onclick = () => { robot?.stopMove(); voice.stopSpeaking(); };
$('center').onclick = () => {
    document.querySelectorAll<HTMLInputElement>('[data-axis]').forEach((el) => { el.value = '0'; });
    robot?.gotoTarget({ head: rpyToMatrix(0, 0, 0).flat(), antennas: [0, 0], body_yaw: 0, duration: 1 });
};
document.querySelectorAll<HTMLInputElement>('[data-axis]').forEach((el) => el.addEventListener('input', manualPose));

$('chat-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const input = $<HTMLTextAreaElement>('chat-input');
    const text = input.value;
    input.value = '';
    void converse(text);
});
$('chat-input').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        $<HTMLFormElement>('chat-form').requestSubmit();
    }
});
const talk = $('talk');
talk.addEventListener('pointerdown', () => void startTalking());
talk.addEventListener('pointerup', () => void stopTalking());
talk.addEventListener('pointerleave', () => void stopTalking());
document.addEventListener('keydown', (e) => {
    if (e.code === 'Space' && !e.repeat && !(e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLInputElement)) {
        e.preventDefault();
        void startTalking();
    }
});
document.addEventListener('keyup', (e) => {
    if (e.code === 'Space') void stopTalking();
});
$<HTMLInputElement>('opt-monitor').onchange = (e) => {
    voice.monitor = (e.target as HTMLInputElement).checked;
    store.set('monitor', voice.monitor ? '1' : '0');
};
$<HTMLInputElement>('opt-frame').onchange = (e) => { agent.attachFrame = (e.target as HTMLInputElement).checked; };
$('new-chat').onclick = () => { agent.reset(); $('transcript').innerHTML = ''; };
$('settings-open').onclick = () => {
    $<HTMLTextAreaElement>('system-prompt').value = store.get('systemPrompt') || config?.systemPrompt || DEFAULT_SYSTEM_PROMPT;
    $<HTMLDialogElement>('settings').showModal();
};
$('settings-save').onclick = () => {
    const value = $<HTMLTextAreaElement>('system-prompt').value.trim();
    store.set('systemPrompt', value === DEFAULT_SYSTEM_PROMPT ? '' : value);
    agent.reset(value || config.systemPrompt || DEFAULT_SYSTEM_PROMPT);
    $('transcript').innerHTML = '';
};
$('logout').onclick = async () => { await api.logout(); location.reload(); };

boot().catch((e) => addMessage('error', `Startup failed: ${(e as Error).message}`));
