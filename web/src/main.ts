import { loadPrefs, prefs } from './prefs.js';
import { ReachyMini, degToRad, localSignalingUrl, rpyToMatrix } from '@pollen-robotics/reachy-mini-sdk';

import { Agent, DEFAULT_SYSTEM_PROMPT, personaPrompt } from './agent.js';
import { ApiError, api, type StudioConfig } from './api.js';
import { goPrivate, initConversation, isTalking } from './conversation.js';
import { initEditMenu } from './editmenu.js';
import { initAgenda } from './agenda.js';
import { initBooks } from './books.js';
import { initExtras } from './extras.js';
import { initFaceHelper } from './facehelper.js';
import { initPrivacy } from './privacy.js';
import { initQuickSave, isHeld, saving } from './quicksave.js';
import { groupMoves, parseTags, pickTake, tagInstructions } from './expressions.js';
import { followVoiceSpeed, initConversationLive, sayToReachy, setLiveSpeed, type Persona } from './convlive.js';
import { initLan } from './lan.js';
import { linked, setLink } from './link.js';
import { initLive3d, onRobotState } from './live3d.js';
import { initRobots, refreshRobots } from './robots.js';
import { openWizard } from './wizard.js';
import { initSettings, loadSettings } from './settings.js';
import { EMOTIONS_DATASET, type ToolContext } from './tools.js';
import { $, ROBOTS_CHANGED, SETTINGS_CHANGED, errText, goto, h, initTabs, on, show, showTab } from './ui.js';
import { Voice } from './voice.js';

const store = prefs;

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

// ------------------------------------------------------------------ who Reachy is, and the welcome

/** The chosen personality (Quick settings), as last read from the robot: also there while the robot is off. */
let persona: Persona | null = null;

function rememberedPersona(): Persona | null {
    try { return JSON.parse(store.get('persona') ?? 'null') as Persona | null; } catch { return null; }
}

/** The typed chat's instructions: the global ones (Settings), then the chosen personality's. */
function chatPrompt(): string {
    const own = persona && persona.name !== 'default' && persona.instructions
        ? personaPrompt(persona.label, persona.instructions) : DEFAULT_SYSTEM_PROMPT;
    const everyone = config.systemPrompt.trim();
    return everyone ? `${everyone}\n\n${own}` : own;
}

/** The model the typed chat uses can't see pictures (Studio found out, and remembers it). */
const chatModel = () => config.llm.model;
const cantSee = () => !!config.llm.textOnly?.includes(chatModel());
const blindText = () => `The AI model ${chatModel()} doesn't work with pictures. Reachy can still talk and move, but it can't see in this chat.`;
/** The model this conversation has already been told about. */
let toldBlind = '';

function tellBlind(before?: HTMLElement) {
    if (!cantSee() || toldBlind === chatModel()) return;
    toldBlind = chatModel();
    const note = addMessage('tool', blindText());
    if (before) before.before(note);
}

/** Where the model is chosen, and in an empty chat: say it when this one can't see. */
function showBlind() {
    show($('welcome-blind'), config.llm.enabled && !!config.robot && cantSee());
    $('welcome-blind').textContent = blindText();
    show($('model-blind'), cantSee());
    $('model-blind').querySelector('span')!.textContent = `${chatModel()} doesn't work with pictures, so Studio doesn't send it any.`;
}

/** An empty chat says hello, and what is still needed before Reachy can answer. */
function welcome() {
    if (!config) return;
    const empty = !$('transcript').childElementCount;
    show($('welcome'), empty);
    show($('transcript'), !empty);
    showBlind();
    if (!empty) return;
    const named = persona && persona.name !== 'default' ? persona.label : config.robot?.name || 'Reachy';
    $('welcome-pic').replaceChildren(...(persona?.picture ? [h('img', { src: persona.picture, alt: '' })] : []));
    $('welcome-title').textContent = `Hi, I'm ${named}!`;
    const act = $('welcome-do');
    const offer = (text: string, label: string, go: () => void) => {
        $('welcome-text').textContent = text;
        act.textContent = label;
        act.onclick = go;
        show(act, true);
    };
    if (!config.robot) {
        $('welcome-title').textContent = "Let's find your Reachy";
        offer('Studio looks for it on your network, connects to it and makes a safety copy.', 'Set up a robot', () => openWizard());
    } else if (!config.llm.enabled || !config.llm.model) {
        offer('I can already move, but I need an AI model before I can chat.', 'Set up my AI', () => showTab('settings#set-ai'));
    } else {
        $('welcome-text').textContent = config.stt.enabled
            ? 'Type below, or keep Hold to talk pressed while you speak.' : 'Type below to talk with me.';
        show(act, false);
    }
}
new MutationObserver(welcome).observe($('transcript'), { childList: true });

window.addEventListener('studio:personality', (e) => {
    const next = (e as CustomEvent<Persona>).detail;
    const { picture: _picture, ...text } = next; // the picture is read again each time; only the words are kept
    if (JSON.stringify(text) !== store.get('persona')) void store.set('persona', JSON.stringify(text));
    persona = next;
    agent?.setPrompt(chatPrompt());
    welcome();
});

// ------------------------------------------------------------------ camera

/** Privacy Mode: no camera here either, until Reachy is woken up. */
let privacy = false;

function snapshot(): string | null {
    if (privacy || !video.videoWidth) return null;
    const scale = Math.min(1, 768 / video.videoWidth);
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    canvas.getContext('2d')!.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.8);
}

// ------------------------------------------------------------------ robot

let connectGeneration = 0;

function disconnect() {
    connectGeneration++;
    robot?.disconnect();
    robot = null;
    setLink(null);
}

const STUCK_MS = 30000;
let stuckTimer: number | undefined;

async function connect(auto = false) {
    const target = config.robot;
    show($('no-robot'), !target);
    show($('video'), !!target);
    if (!target) {
        disconnect();
        setStatus('No robot');
        return;
    }
    const generation = ++connectGeneration;
    robot?.disconnect();
    const relay = target.connection === 'relay' ? target.relay : null;
    if (target.connection === 'relay' && (!relay?.url || !relay.token)) {
        setStatus('Not connected', 'err');
        addMessage('error', `${target.name} is set to connect through your relay, but that isn't set up yet. `).append(goto('Set it up', 'settings#set-relay'));
        return;
    }
    // On your network: straight to the robot. Through a relay: the SDK's relay
    // mode, the same protocol for Hugging Face and your own Worker.
    const url = relay ? relay.url! : localSignalingUrl(target.host, target.signalingPort);
    const r = new ReachyMini({
        signalingUrl: url,
        appName: 'reachy_mini_local_studio',
        ...(!relay && target.token ? { token: target.token } : {}),
        ...(relay?.mode === 'cloudflare' ? { iceServers: [{ urls: 'stun:stun.cloudflare.com:3478' }] } : {}),
    });
    robot = r;
    // Events from a connection that was replaced since must not touch the UI.
    const current = () => generation === connectGeneration;
    r.attachVideo(video);
    // If the robot software restarted (an update, say), the robot comes back under a
    // new id and the SDK can keep calling the old one. Not live again within a while:
    // start over, which finds the robot afresh.
    const recover = () => {
        window.clearTimeout(stuckTimer);
        stuckTimer = window.setTimeout(() => {
            if (current() && r.state !== 'streaming') { setStatus('Reconnecting…', 'busy'); void connect(true); }
        }, STUCK_MS);
    };
    recover();
    r.addEventListener('disconnected', () => { if (current()) { setStatus('Disconnected', 'err'); setLink(null); recover(); } });
    r.addEventListener('sessionStopped', () => { if (current()) { setStatus('Session ended', 'err'); recover(); } });
    r.addEventListener('state', (e) => { if (current()) onRobotState((e as CustomEvent).detail); });
    r.addEventListener('sessionReconnecting', () => { if (current()) { setStatus('Reconnecting…', 'busy'); recover(); } });
    r.addEventListener('streaming', () => {
        if (!current()) return;
        window.clearTimeout(stuckTimer);
        setStatus('Connected', 'ok');
        setLink(r);
        void voice.attach(r);
        applyVideoWanted();
    });
    setStatus('Connecting…', 'busy');
    try {
        if (relay) {
            const wanted = relay.robotName.toLowerCase();
            await r.autoConnect({
                token: relay.token!,
                autoPickIfSingle: false,
                filterBusy: false,
                pickRobot: async (list) => list.find((x) => (x.name ?? '').toLowerCase() === wanted)?.id ?? null,
            });
        } else {
            await r.autoConnect();
        }
        if (!current()) return;
        window.clearTimeout(stuckTimer);
        setStatus('Connected', 'ok');
        setLink(r);
        await voice.attach(r);
        void loadEmotions();
    } catch (e) {
        if (!current()) return;
        setStatus('Not connected', 'err');
        if (!auto) {
            addMessage('error', relay ? `Can't reach ${target.name} through your relay. Is it switched on?`
                : `Can't reach ${target.name}. Is it switched on, and on the same Wi-Fi as this computer?`)
                .append(h('details', {}, h('summary', {}, 'Details'), `${url}: ${(e as Error).message}`));
            if (!relay) void sayHotspot();
        }
        recover(); // keep trying quietly, so Studio is back as soon as the robot is
    }
}

let hotspotNote: HTMLElement | undefined;

/** The robot can't be reached: is it because it lost its Wi-Fi and turned its own hotspot on? */
async function sayHotspot() {
    const res = await api.discover().catch(() => null);
    if (!res || !(res.hotspot.inRange || res.found.some((f) => f.hotspot))) return;
    const open = h('button', { type: 'button', className: 'secondary' }, 'Put it back on your Wi-Fi');
    open.onclick = () => openWizard();
    hotspotNote?.remove(); // once is enough, however often Connect is pressed
    hotspotNote = addMessage('error', "A Reachy Mini in range has its own hotspot on: it isn't on your Wi-Fi. ");
    hotspotNote.append(open);
}

// ------------------------------------------------------------------ dashboard

let dashTimer: number | undefined;

async function refreshDashboard() {
    const target = config?.robot;
    $('dash-host').textContent = target ? `${target.host}` : '–';
    if (!target) {
        $('dash-state').textContent = '–';
        $('dash-version').textContent = '–';
        return;
    }
    try {
        const st = await api.robotStatus(target.id);
        const d = st.daemon ?? {};
        $('dash-state').textContent = !st.reachable ? 'offline'
            : !st.authorized ? 'access token missing or wrong (Settings, Robots, Advanced)' : String(d.state ?? 'online');
        $('dash-version').textContent = String(d.version ?? '–');
    } catch { /* keep last values */ }
}

async function loadVolume() {
    try {
        const v = await api.robot<{ volume: number }>('volume/current');
        $<HTMLInputElement>('volume').value = String(v.volume);
        $('volume-value').textContent = `${v.volume}%`;
    } catch { $('volume-value').textContent = ''; }
}

let volumeTimer: number | undefined;
function setVolume() {
    const value = Number($<HTMLInputElement>('volume').value);
    $('volume-value').textContent = `${value}%`;
    clearTimeout(volumeTimer);
    // The slider is also the volume Reachy starts with (our robot software remembers it).
    volumeTimer = window.setTimeout(() => {
        void api.robot('volume/set', { volume: value }).catch(() => {});
        void api.robot('volume/startup', { volume: value }).catch(() => {});
    }, 250);
}

function startDashboard() {
    clearInterval(dashTimer);
    void refreshDashboard();
    void loadVolume();
    dashTimer = window.setInterval(() => {
        if (!document.hidden && !$('tab-quick').classList.contains('hidden')) void refreshDashboard();
    }, 5000);
}

// ------------------------------------------------------------------ robot picker (header)

async function refreshRobotSelect() {
    const { robots, active } = await api.robots();
    const sel = $<HTMLSelectElement>('robot-select');
    sel.innerHTML = '';
    for (const r of robots) sel.add(new Option(r.name, r.id, false, r.id === active));
    show(sel, robots.length > 1);
}

/** Reload the config (selected robot, models...) and reconnect if the robot changed. */
/** Bring the robot's own settings in line with Studio's (its settings file has the master copy). */
async function syncRobotSettings() {
    const id = config?.robot?.id;
    if (!id) return;
    try {
        const r = await api.syncRobotSettings(id);
        if (r.changed.length) addMessage('tool', `Brought ${r.changed.join(', ')} on the robot in line with Studio's settings.`);
        if (r.needsBackup) {
            addMessage('tool', `The robot's ${r.differs.join(', ')} differ from Studio's settings. Studio changes `
                + 'nothing on a robot until a verified backup of it is on this computer (Settings, Robots, Back up now).');
        }
    } catch { /* the robot is off: brought in line next time */ }
}

async function reloadConfig(force = false) {
    const before = config?.robot;
    config = await api.config();
    const after = config.robot;
    const changed = force || before?.id !== after?.id || before?.host !== after?.host
        || before?.token !== after?.token || before?.signalingPort !== after?.signalingPort
        || before?.connection !== after?.connection;
    if (before && after && before.id === after.id && before.connection !== after.connection && after.away !== undefined) {
        addMessage('tool', after.connection === 'relay'
            ? `${after.name} isn't on this network: reaching it through your relay.`
            : `${after.name} is on this network again: reaching it directly.`);
    }
    if (changed && (force || !config.manualConnections)) {
        void connect();
        startDashboard();
        void syncRobotSettings();
    }
    applyVoiceAvailability();
}

function applyVoiceAvailability() {
    const speak = $<HTMLInputElement>('opt-speak');
    if (isHeld(speak) && config.tts.enabled) { /* the user's choice waits for Save */ }
    else if (!config.tts.enabled) speak.checked = false;
    else if (speak.disabled) speak.checked = store.get('speak') !== '0'; // speech was just turned on
    $<HTMLInputElement>('opt-speak').disabled = !config.tts.enabled;
    show($('opt-speak-why'), !config.tts.enabled);
    // The speed is for the chat's voice and for Reachy talking on its own; only "Hear it" needs speech here.
    $<HTMLButtonElement>('voice-speed-try').disabled = !config.tts.enabled;
    $<HTMLInputElement>('voice-speed').value = String(config.tts.speed ?? 1);
    $<HTMLInputElement>('voice-speed').dispatchEvent(new Event('input'));
    $<HTMLButtonElement>('talk').disabled = !config.stt.enabled;
    $('talk').title = config.stt.enabled ? 'Hold to talk (or hold the space bar outside the text box)'
        : 'Needs speech recognition: Settings, AI & connections, Voice';
    welcome();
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
    canSee: () => !cantSee(),
    emotions: () => emotions,
    promptExtra: () => tagInstructions(groupMoves(emotions)),
};

/** The AI's [feeling] tags: act them out (a random take of each), and keep them out of the chat and speech. */
function actOut(reply: string): string {
    const groups = groupMoves(emotions);
    const { text, feelings } = parseTags(reply, groups);
    const first = feelings[0];
    const move = first ? pickTake(groups.get(first) ?? []) : undefined;
    if (move && robot) {
        try {
            robot.playRecordedMove(move, { dataset: EMOTIONS_DATASET, initialGotoDuration: 0.5 });
        } catch { /* not connected right now: just no gesture */ }
    }
    return text;
}
let agent: Agent;
let busy = false;

async function converse(text: string) {
    text = text.trim();
    if (!text || busy) return;
    if (!config.llm.enabled) {
        addMessage('error', 'I need an AI model before I can chat. ').append(goto('Set up my AI', 'settings#set-ai'));
        return;
    }
    if (!config.llm.model) {
        addMessage('error', 'I need an AI model before I can chat. ').append(goto('Pick one', 'settings#set-ai'));
        return;
    }
    busy = true;
    $<HTMLButtonElement>('send').disabled = true;
    tellBlind();
    addMessage('user', text);
    const pending = addMessage('pending', 'Thinking…');
    let moved = false;
    let pictureNote = false;
    try {
        const reply = await agent.send(text, {
            // Moves and feelings are for seeing on the robot, not for reading. A picture goes to the AI: say so.
            onToolResult: (name, result) => {
                if (result.startsWith('error')) return;
                if (name === 'look') pending.before(h('div', { className: 'msg tool' }, 'Took a picture'));
                else if (name !== 'get_pose') moved = true;
            },
            onPictureSkipped: () => {
                if (!pictureNote) pending.before(h('div', { className: 'msg tool' }, 'The AI server failed on the picture, so this answer is without it'));
                pictureNote = true;
            },
            onTextOnly: () => {
                (config.llm.textOnly ??= []).push(chatModel());
                tellBlind(pending);
                showBlind();
            },
        });
        pending.remove();
        const said = reply ? actOut(reply) : '';
        if (!said && (moved || reply)) addMessage('tool', 'Answered with a move, no words');
        if (said) {
            addMessage('assistant', said);
            if ($<HTMLInputElement>('opt-speak').checked && config.tts.enabled && robot?.state === 'streaming') {
                await voice.speak(said, persona?.voice || undefined).catch((e) => addMessage('error', `Speech failed: ${(e as Error).message}`));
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
        addMessage('error', 'Speech recognition is off. ').append(goto('Turn it on', 'settings#set-voice'));
        return;
    }
    try {
        voice.startListening(robot);
        $('talk').classList.add('recording');
        $('talk').querySelector('.label')!.textContent = 'Listening… let go to send';
    } catch (e) {
        addMessage('error', String((e as Error).message));
    }
}

async function stopTalking() {
    if (!voice.listening) return;
    $('talk').classList.remove('recording');
    $('talk').querySelector('.label')!.textContent = 'Hold to talk';
    try {
        const text = await voice.stopListening();
        if (text) await converse(text);
    } catch (e) {
        addMessage('error', `Speech recognition failed: ${(e as Error).message}`);
    }
}

// ------------------------------------------------------------------ boot

/** Quick settings → Voice speed: saved in Studio's settings, used for Reachy's spoken replies. */
function initVoiceSpeed() {
    const slider = $<HTMLInputElement>('voice-speed');
    const label = $('voice-speed-value');
    const note = $('voice-speed-note');
    const showValue = () => { label.textContent = `${Number(slider.value).toFixed(2).replace(/0$/, '')}×`; };
    slider.value = String(config.tts.speed ?? 1);
    showValue();
    const save = async () => {
        const speed = Number(slider.value);
        try {
            await api.saveSettings({ tts_speed: speed });
            config.tts.speed = speed;
            note.textContent = '';
        } catch (e) { note.textContent = `Not saved: ${errText(e)}`; return; }
        // Reachy talking on its own (the conversation app) uses the same speed.
        try {
            const live = await setLiveSpeed(speed);
            note.textContent = live ? `Saved. Talking on its own: ${live}` : 'Saved.';
        } catch (e) { note.textContent = `Saved for the chat. ${errText(e)}`; }
    };
    followVoiceSpeed(() => Number(slider.value));
    slider.oninput = showValue;
    slider.onchange = () => void save();
    $('voice-speed-reset').onclick = () => { slider.value = '1'; showValue(); void save(); };
    $('voice-speed-try').onclick = async () => {
        if (!config.tts.enabled) { note.textContent = 'Set up speech first (Settings, AI & connections).'; return; }
        note.textContent = 'Speaking…';
        try {
            const audio = new Audio(URL.createObjectURL(
                await api.tts('Howdy! This is how fast I talk now.', undefined, Number(slider.value))));
            await audio.play();
            note.textContent = '';
        } catch (e) { note.textContent = errText(e); }
    };
}

async function start() {
    await loadPrefs();
    applyView();
    config = await api.config();
    persona ??= rememberedPersona();
    agent = new Agent(toolCtx, chatPrompt());
    welcome();
    $<HTMLInputElement>('opt-monitor').checked = store.get('monitor') === '1';
    $<HTMLInputElement>('opt-frame').checked = agent.attachFrame = store.get('frame') === '1';
    $<HTMLInputElement>('opt-speak').checked = store.get('speak') !== '0';
    voice.monitor = $<HTMLInputElement>('opt-monitor').checked;
    applyVoiceAvailability();
    initVoiceSpeed();
    initQuickSave();
    applyVideoWanted();
    await Promise.all([refreshRobotSelect(), refreshRobots(), loadSettings()]);
    // "Disable automatic connections": nothing connects until you press Connect.
    const auto = !config.manualConnections;
    if (auto) {
        void connect();
        void syncRobotSettings();
    }
    // Each part starts on its own: one that fails doesn't leave the others dead.
    const parts: [string, () => void][] = [
        ['the dashboard', () => { if (auto) startDashboard(); }],
        ['the 3D view', () => initLive3d(() => !!config?.robot)],
        ['Quick settings', initExtras],
        ['Timers and lists', initAgenda],
        ['Books', initBooks],
        ['the Edit menu', initEditMenu],
        ['the conversation controls', () => initConversationLive({ addMessage })],
        ['face recognition', initFaceHelper],
        ['Privacy & logs', initPrivacy],
    ];
    for (const [name, init] of parts) {
        try {
            init();
        } catch (e) {
            addMessage('error', `Couldn't start ${name}: ${(e as Error).message}`);
        }
    }
    if (!config.robot) showTab('robots');
    // First start: walk the user through it. Not once a robot is set up (it is
    // marked done when a backup finishes, even with the wizard closed); the
    // wizard stays available from "Set up a robot" and Settings.
    try {
        const settings = await api.settings();
        if (!settings.setup_done && !config.robot) openWizard();
    } catch { /* Settings unavailable: the Robots tab still works */ }
}

async function boot() {
    const session = await api.session();
    show($('logout'), session.auth_required);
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

initLan(); // first: it wraps parts of the page
initRobots();
initSettings();
initConversation();
document.getElementById('rerun-wizard')!.onclick = () => openWizard();
initTabs();
$('update-pill').onclick = () => showTab('quick#versions');
window.addEventListener('studio:notice', (e) => addMessage('error', (e as CustomEvent<string>).detail));
window.addEventListener('studio:tab', (e) => {
    if ((e as CustomEvent<string>).detail === 'quick') { void refreshDashboard(); void loadVolume(); }
});
// The camera view folds away like the 3D view, and stays the way it was left.
const cameraBox = $<HTMLDetailsElement>('camera-box');
cameraBox.open = store.get('camera') !== '0';
cameraBox.addEventListener('toggle', () => {
    store.set('camera', cameraBox.open ? '1' : '0');
    // The video keeps playing while folded; start it again if the browser paused it.
    if (cameraBox.open) void $<HTMLVideoElement>('video').play().catch(() => {});
});
$('open-settings').onclick = () => showTab('settings-home');
$('settings-back').onclick = () => showTab('control');

// Look: theme, and whether the 3D view shows on the Reachy tab.
function applyTheme(theme: string) {
    if (theme === 'light' || theme === 'dark') document.documentElement.dataset.theme = theme;
    else delete document.documentElement.dataset.theme;
}
const themeSelect = $<HTMLSelectElement>('theme');
themeSelect.value = store.get('theme') ?? 'auto';
applyTheme(themeSelect.value);
themeSelect.onchange = () => { applyTheme(themeSelect.value); saving(store.set('theme', themeSelect.value)); };
// Shown at once, kept with Save.
window.addEventListener('studio:held', (e) => { if ((e as CustomEvent).detail === themeSelect) applyTheme(themeSelect.value); });
// The camera view is off unless chosen: video costs the robot a good share of its processor.
// The robot gets no video to send while nothing here needs it (the view, or the chat's camera).
const cameraView = $<HTMLInputElement>('opt-camera-view');
cameraView.checked = store.get('camera-view') === '1';
function applyVideoWanted() {
    show($('camera-box'), cameraView.checked);
    applyLayout();
    const wanted = !privacy && (cameraView.checked || !!agent?.attachFrame);
    (robot as unknown as { setVideo?: (on: boolean) => boolean } | null)?.setVideo?.(wanted);
    if (wanted) void $<HTMLVideoElement>('video').play().catch(() => {});
}
cameraView.onchange = () => {
    saving(store.set('camera-view', cameraView.checked ? '1' : '0'));
    applyVideoWanted();
};
show($('camera-box'), cameraView.checked);
// What the Reachy tab shows beside the conversation (Quick settings, Look). With
// none of it on, the tab is the conversation alone, in one column.
const PANELS: Array<[string, string, string]> = [  // switch, saved as, panel
    ['opt-3d', 'show3d', 'live3d'],
    ['opt-expressions', 'show-expressions', 'moves'],
    ['opt-manual', 'show-manual', 'manual'],
    ['opt-agenda', 'show-agenda', 'agenda'],
];
function applyLayout() {
    let side = cameraView.checked;
    for (const [sw, , panel] of PANELS) {
        const on = $<HTMLInputElement>(sw).checked;
        show($(panel), on);
        side ||= on;
    }
    show(document.querySelector<HTMLElement>('#tab-control > .robot')!, side);
    $('tab-control').classList.toggle('one-col', !side);
}
for (const [sw, key, panel] of PANELS) {
    const input = $<HTMLInputElement>(sw);
    input.onchange = () => {
        saving(store.set(key, input.checked ? '1' : '0'));
        applyLayout();
        if (input.checked && (panel === 'moves' || panel === 'agenda')) $(panel).dispatchEvent(new Event('toggle'));
    };
}
/** Show the window the way it was left (again once the saved choices have loaded). */
function applyView() {
    cameraBox.open = store.get('camera') !== '0';
    themeSelect.value = store.get('theme') ?? 'auto';
    applyTheme(themeSelect.value);
    cameraView.checked = store.get('camera-view') === '1';
    show($('camera-box'), cameraView.checked);
    for (const [sw, key] of PANELS) $<HTMLInputElement>(sw).checked = store.get(key) === '1';
    applyLayout();
}
applyView();
$<HTMLSelectElement>('robot-select').onchange = async (e) => {
    await api.selectRobot((e.target as HTMLSelectElement).value);
    window.dispatchEvent(new Event(ROBOTS_CHANGED));
};
on(ROBOTS_CHANGED, () => { void refreshRobotSelect(); void reloadConfig(); });
// Home or away: Studio picks the route by itself (direct on the home network, else your relay).
window.setInterval(() => { if (config) void reloadConfig().catch(() => {}); }, 15000);
on(SETTINGS_CHANGED, async () => {
    await reloadConfig();
    agent.setPrompt(chatPrompt());
    welcome();
    showBlind();
});
$('connect').onclick = async () => {
    // Look again how to reach it (this network, your relay or a search), then connect.
    if (config?.robot) await api.lookForRobot(config.robot.id).catch(() => null);
    await reloadConfig(true);
};
$('logout').onclick = async () => { await api.logout(); location.reload(); };
$('volume').addEventListener('input', setVolume);
const setPrivacy = (on: boolean) => {
    privacy = on;
    if (!on) show($('private-pill'), false);
    applyVideoWanted();
};
window.addEventListener('studio:privacy', () => setPrivacy(true)); // on its way: the camera goes off first
window.addEventListener('studio:private', () => show($('private-pill'), true));
window.addEventListener('studio:awake', () => setPrivacy(false));
window.addEventListener('studio:talking', (e) => { if ((e as CustomEvent<boolean>).detail) setPrivacy(false); });
$('wake').addEventListener('click', () => window.dispatchEvent(new CustomEvent('studio:awake')));
$('wake').onclick = () => void robot?.wakeUp().catch((e) => addMessage('error', String(e)));
// Asleep means private: the conversation app stops too, or Reachy would go on listening.
$('sleep').onclick = async () => {
    const problem = await goPrivate();
    if (problem) addMessage('error', `Reachy isn't asleep: ${problem}`);
};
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
    // While Reachy talks on its own, a typed message goes to it (it says it in its own voice).
    if (isTalking() && linked()) void sayToReachy(text);
    else void converse(text);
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
/** Whether the space bar means "talk" here: on the Reachy tab, and not on something it already works on (a button, a list). */
function spaceTalks(target: EventTarget | null): boolean {
    if ($('tab-control').classList.contains('hidden') || document.querySelector('dialog[open]')) return false;
    if (!(target instanceof Element) || target.closest('#talk')) return true;
    return !target.closest('button, a, input, textarea, select, summary, video, [contenteditable], [role]:not(main)');
}
document.addEventListener('keydown', (e) => {
    if (e.code === 'Space' && !e.repeat && spaceTalks(e.target)) {
        e.preventDefault();
        void startTalking();
    }
});
document.addEventListener('keyup', (e) => {
    if (e.code === 'Space') void stopTalking();
});
$<HTMLInputElement>('opt-monitor').onchange = (e) => {
    voice.monitor = (e.target as HTMLInputElement).checked;
    saving(store.set('monitor', voice.monitor ? '1' : '0'));
};
$<HTMLInputElement>('opt-frame').onchange = (e) => {
    agent.attachFrame = (e.target as HTMLInputElement).checked;
    saving(store.set('frame', agent.attachFrame ? '1' : '0'));
    applyVideoWanted();
};
$<HTMLInputElement>('opt-speak').onchange = (e) => {
    saving(store.set('speak', (e.target as HTMLInputElement).checked ? '1' : '0'));
};
$('new-chat').onclick = () => { agent.reset(); toldBlind = ''; $('transcript').innerHTML = ''; };
$('model-see').onclick = async () => {
    try {
        config.llm.textOnly = (await api.picturesAgain(chatModel())).textOnly;
        toldBlind = '';
        showBlind();
    } catch (e) {
        addMessage('error', errText(e));
    }
};

boot().catch((e) => addMessage('error', `Startup failed: ${(e as Error).message}`));
