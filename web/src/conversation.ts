/**
 * Conversation tab: the conversation app on the robot (decision 25).
 * Install our local-first version, its main settings, start / stop,
 * start by antenna touch.
 */

import { ApiError, api, type ConversationSettings, type ConversationState, type Job } from './api.js';
import { rpc } from './link.js';
import { initCalendars } from './calendars.js';
import { completeWeather, initWeather, showWeather } from './weather.js';
import { $, ROBOTS_CHANGED, SETTINGS_CHANGED, confirmBox, errText, h, lostTrack, on, show, working } from './ui.js';

const FIELDS = ['voiceUrl', 'timezone', 'followUpSeconds', 'searchUrl', 'weatherUrl', 'weatherLocation', 'weatherPlace',
    'weatherUnits', 'weatherGeocodingUrl', 'newsFeeds'] as const;
const AREAS = ['calendar', 'lists', 'timers'];
const NEED_BACKUP = 'Back up the robot first (Robots tab, Backups).';

let robotId: string | null = null;
let robotName = '';
let busy = false;
let backedUp = false;
interface AppBackup { name: string; version: string | null; release: string; bytes: number; created: string }
let appBackups: AppBackup[] = [];
let installed: { installed: boolean; version?: string; ours?: boolean; release?: string } | null = null;
let state: ConversationState | null = null;
let settingsLoaded = false;
let lastTalking: boolean | null = null;

function sshBody(): Record<string, string> {
    const user = document.getElementById('ssh-user') as HTMLInputElement | null;
    const pass = document.getElementById('ssh-pass') as HTMLInputElement | null;
    return { sshUser: user?.value || 'pollen', sshPassword: pass?.value || '' };
}

function note(text: string, error = false) {
    const n = $('cv-note');
    n.textContent = text;
    n.className = error ? 'error' : 'hint';
}

function render() {
    const list = $('cv-status');
    list.innerHTML = '';
    const item = (ok: boolean | null, label: string, detail: string) => list.append(
        h('li', { className: ok === true ? 'ok' : ok === false ? 'err' : 'skip' },
            h('strong', {}, `${ok === true ? '✓' : ok === false ? '✗' : '–'} ${label}: `), detail));

    if (installed) {
        if (!installed.installed) item(false, 'Conversation app', 'not installed');
        else if (installed.ours) {
            item(true, 'Conversation app', `ours ${installed.release || installed.version}`
                + (state && installed.release && installed.release !== state.release ? ` (Studio has ${state.release})` : ''));
        } else item(false, 'Conversation app', `Pollen's ${installed.version}: uses Pollen's cloud for the voice`);
    } else if (robotId) item(null, 'Conversation app', busy ? 'checking…' : 'not checked');

    if (state?.reachable) {
        const running = state.running?.name === state.app && !/stopped|error|done/i.test(state.running?.state ?? '');
        item(running ? true : null, 'Talking', running ? `yes (${state.running?.state})`
            : state.running?.name ? `no (${state.running.name} is running)` : 'no');
        $<HTMLInputElement>('cv-wake').checked = state.wakeApp === state.app;
        const page = $<HTMLAnchorElement>('cv-page');
        page.href = state.settingsPage;
    } else if (state) {
        item(false, 'Robot', state.detail ?? 'not reachable');
    }

    const ours = !!installed?.ours;
    const ready = !!robotId && !busy && !!state?.reachable;
    $<HTMLButtonElement>('cv-install').textContent = ours
        ? (installed?.release === state?.release ? 'Reinstall our conversation app' : `Update to ${state?.release ?? 'the latest'}`)
        : 'Install our conversation app';
    $<HTMLButtonElement>('cv-install').disabled = !ready || !backedUp;
    $<HTMLButtonElement>('cv-install').title = backedUp ? '' : NEED_BACKUP;
    // Going back to Pollen's app only makes sense while ours is installed.
    $<HTMLButtonElement>('cv-pollen').disabled = !ready || !backedUp || !installed?.ours;
    const last = appBackups[0];
    $<HTMLButtonElement>('cv-undo').disabled = !ready || !backedUp || !last;
    $('cv-undo-note').textContent = last
        ? `Would put back ${last.release || last.version} (backed up ${last.created.replace('T', ' ')}).`
        : 'No backup of the conversation app on this computer yet.';
    $<HTMLButtonElement>('cv-pollen').title = backedUp ? '' : NEED_BACKUP;
    // Start while it isn't talking, Stop while it is.
    const talking = isTalking();
    $<HTMLButtonElement>('cv-start').disabled = !ready || !installed?.installed || talking;
    $<HTMLButtonElement>('cv-start').title = talking ? 'Reachy is already talking on its own.' : '';
    $<HTMLButtonElement>('cv-stop').disabled = !ready || !talking;
    $<HTMLInputElement>('cv-wake').disabled = !ready || !ours || !backedUp;
    $<HTMLButtonElement>('cv-save').disabled = !ready || !ours || !backedUp;
    $<HTMLInputElement>('cv-faces').disabled = !ready || !ours || !backedUp || !settingsLoaded;
    // The app serves its own page only while it runs (while Reachy talks on its own).
    const pageUp = ready && !!installed?.installed && isTalking();
    $('cv-page').setAttribute('aria-disabled', String(!pageUp));
    $('cv-page').title = pageUp ? '' : "The app's page is there only while Reachy talks on its own: press Start talking first.";
    if (robotId && !backedUp) note(NEED_BACKUP, true);
    syncQuick();
}

/** The Quick settings tab has the everyday part of this tab: start, stop, antenna wake. */
function syncQuick() {
    const wake = $<HTMLInputElement>('cv-wake');
    $<HTMLInputElement>('q-cv-wake').checked = wake.checked;
    $<HTMLInputElement>('q-cv-wake').disabled = wake.disabled;
    // Name mode is saved with the rest of the settings: only once they're loaded from the robot.
    const canSave = !$<HTMLButtonElement>('cv-save').disabled && settingsLoaded;
    for (const id of ['q-cv-nameMode', 'q-cv-speakFirst']) $<HTMLInputElement>(id).disabled = !canSave;
    const running = isTalking();
    if (running !== lastTalking) {
        lastTalking = running;
        window.dispatchEvent(new CustomEvent('studio:talking', { detail: running }));
    }

    // Reachy tab: the talking-head button turns the conversation on and off.
    const head = $<HTMLButtonElement>('converse');
    const ready = !!robotId && !busy && !!state?.reachable && installed?.installed !== false;
    head.disabled = !ready && !running;
    head.classList.toggle('on', running);
    head.setAttribute('aria-pressed', String(running));
    head.title = busy ? 'Working on it…'
        : running ? 'Reachy is talking on its own: click to stop'
            : !robotId || !state?.reachable ? 'Reachy talks on its own (robot not reachable)'
                : installed?.installed === false ? 'Reachy talks on its own: set it up in Settings, Conversation app'
                    : 'Let Reachy talk on its own (it listens and answers by itself)';
    $('q-cv-note').textContent = !robotId ? 'No robot yet.'
        : busy ? 'Working on it…'
            : !state?.reachable ? 'Reachy is not reachable right now.'
                : !installed?.installed ? 'Not set up yet: Settings, Conversation app.'
                    : !installed.ours ? "Reachy has Pollen's conversation app, which needs Pollen's cloud. Install ours under Settings, Conversation app."
                        : running ? 'Reachy is talking on its own now.' : 'Ready.';
}

/** Built-in voice or the user's own speech-to-speech server: show what applies. */
function showVoiceSource() {
    const builtin = $<HTMLSelectElement>('cv-voiceSource').value === 'builtin';
    show($('cv-voiceUrl-row'), !builtin);
    $('cv-voice-hint').textContent = builtin
        ? 'Built in: the conversation app on the robot listens, asks your AI model and speaks with your voice server, '
          + 'using Settings, AI & connections (pick the model there). Studio copies them to the robot when you save, '
          + 'and again whenever you change them.'
        : 'Your own speech-to-speech server: its address, e.g. ws://192.168.1.20:8765/v1/realtime.';
}

function fill(s: ConversationSettings) {
    for (const f of FIELDS) $<HTMLInputElement>(`cv-${f}`).value = String(s[f] ?? '');
    $<HTMLSelectElement>('cv-weatherUnits').value = s.weatherUnits === 'fahrenheit' ? 'fahrenheit' : 'celsius';
    showWeather();
    $<HTMLInputElement>('cv-faces').checked = !!s.facesEnabled;
    // Not set up yet (no voice server address): the built-in voice is the natural start.
    $<HTMLSelectElement>('cv-voiceSource').value = s.voiceSource === 'builtin' || !s.voiceUrl ? 'builtin' : 'server';
    showVoiceSource();
    $<HTMLInputElement>('cv-nameMode').checked = !!s.nameMode;
    $<HTMLInputElement>('cv-nameListener').checked = s.nameListener !== false;
    for (const id of ['cv-speakFirst', 'q-cv-speakFirst']) $<HTMLInputElement>(id).checked = s.speakFirst !== false;
    $<HTMLInputElement>('cv-newsFeeds').value = (s.newsFeeds || '').split(' ').join('\n');
    for (const id of ['briefing', 'followUps', 'activities'] as const) $<HTMLInputElement>(`cv-${id}`).checked = !!s[id];
    const only = (s.householdOnly || 'calendar').split(',');
    for (const a of AREAS) $<HTMLInputElement>(`cv-only-${a}`).checked = only.includes(a);
    const [from, to] = (s.quietHours || '-').split('-');
    $<HTMLInputElement>('cv-quietFrom').value = from ?? '';
    $<HTMLInputElement>('cv-quietTo').value = to ?? '';
    settingsLoaded = true;
    $<HTMLInputElement>('q-cv-nameMode').checked = !!s.nameMode;
}

/** Is the conversation app running on the robot (Reachy talking on its own)? */
export function isTalking(): boolean {
    return !!state?.reachable && state.running?.name === state.app
        && !/stopped|error|done/i.test(state.running?.state ?? '');
}

function collect(): Record<string, unknown> {
    completeWeather();
    const out: Record<string, unknown> = {
        nameMode: $<HTMLInputElement>('cv-nameMode').checked,
        nameListener: $<HTMLInputElement>('cv-nameListener').checked,
        speakFirst: $<HTMLInputElement>('cv-speakFirst').checked,
        quietHours: ['cv-quietFrom', 'cv-quietTo'].map((id) => $<HTMLInputElement>(id).value).join('-').replace(/^-$/, ''),
        briefing: $<HTMLInputElement>('cv-briefing').checked,
        followUps: $<HTMLInputElement>('cv-followUps').checked,
        activities: $<HTMLInputElement>('cv-activities').checked,
        householdOnly: AREAS.filter((a) => $<HTMLInputElement>(`cv-only-${a}`).checked).join(',') || 'none',
        name: robotName, // Reachy has one name: the robot's (Settings, Robots)
        voiceSource: $<HTMLSelectElement>('cv-voiceSource').value,
    };
    for (const f of FIELDS) out[f] = $<HTMLInputElement>(`cv-${f}`).value.trim();
    return out;
}

/** Run a robot task (SSH) and show its log here. */
async function task(action: string, extra: Record<string, unknown> = {}): Promise<Job | null> {
    if (!robotId) return null;
    let jobId: string;
    try {
        jobId = (await api.daemon(robotId, { action, ...sshBody(), ...extra })).job;
    } catch (e) {
        if (e instanceof ApiError && e.status === 409) note(/backup/i.test(errText(e)) ? NEED_BACKUP : 'Another robot task is running; try again in a moment.', true);
        else note(errText(e), true);
        return null;
    }
    busy = true;
    const quiet = action === 'conversation';
    const done = quiet ? () => {} : working();
    render();
    const panel = $('cv-job');
    const log = $('cv-job-log');
    if (!quiet) {
        show(panel, true);
        log.textContent = '';
        panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    }
    let since = 0;
    let job: Job;
    try {
        for (;;) {
            job = await api.job(jobId, since);
            since = job.next;
            if (!quiet) {
                $('cv-job-title').textContent = job.title;
                const st = $('cv-job-state');
                st.textContent = job.state === 'running' ? 'working…' : job.state;
                st.className = `pill ${job.state === 'running' ? 'busy' : job.state === 'done' ? 'ok' : 'err'}`;
                if (job.lines.length) {
                    log.textContent += job.lines.join('\n') + '\n';
                    log.scrollTop = log.scrollHeight;
                    // The latest step, next to the buttons too: the log may be out of sight.
                    if (job.state === 'running') note(`Working: ${job.lines[job.lines.length - 1]}`);
                }
            }
            if (job.state !== 'running') break;
            await new Promise((r) => setTimeout(r, 700));
        }
        if (job.state === 'failed') note(job.error?.split('\n')[0] ?? 'Failed.', true);
        const res = job.result as { conversation?: typeof installed; settings?: ConversationSettings;
            appBackups?: AppBackup[] } | null;
        if (res?.conversation) installed = res.conversation;
        if (res?.appBackups) appBackups = res.appBackups;
        if (res?.settings) fill(res.settings);
        return job;
    } catch (e) {
        note(errText(e), true);
        lostTrack($('cv-job-state'));
        return null;
    } finally {
        done();
        busy = false;
        render();
    }
}

async function loadState() {
    if (!robotId) return;
    try {
        state = await api.conversation(robotId);
    } catch (e) {
        state = { app: '', release: '', settingsPage: '', reachable: false, detail: errText(e) };
    }
    try {
        const b = await api.backups(robotId);
        backedUp = b.verified || !b.required;
    } catch {
        backedUp = false;
    }
    render();
}

export async function refreshConversation() {
    const cfg = await api.config().catch(() => null);
    robotId = cfg?.robot?.id ?? null;
    robotName = cfg?.robot?.name ?? '';
    $('cv-robot').textContent = robotId ? robotName : '';
    installed = null;
    note(robotId ? '' : 'Choose the robot to control first (Robots tab).', !robotId);
    render();
    if (!robotId) return;
    await loadState();
    if (state?.reachable && !busy) await task('conversation');
    // (Renamed since? Looking brings the robot in line with Studio's settings, its one name included.)
}

/** Returns whether it worked. */
async function control(what: 'start' | 'stop' | 'wake' | 'privacy', body: Record<string, unknown> = {}): Promise<boolean> {
    if (!robotId) return false;
    busy = true;
    render();
    try {
        state = await api.conversationDo(robotId, what, body);
        note(what === 'start' ? 'Starting: say hello to Reachy (give it a few seconds).'
            : what === 'stop' ? 'Stopped.' : what === 'privacy' ? 'Reachy is asleep.' : 'Saved on the robot.');
        return true;
    } catch (e) {
        note(errText(e), true);
        await loadState();
        return false;
    } finally {
        busy = false;
        render();
    }
}

/** Asleep, with nothing on the robot listening or looking: the conversation app is stopped too. */
async function privacyMode() {
    const say = (text: string) => { $('q-privacy-note').textContent = text; };
    if (!robotId) { say('Connect to Reachy first.'); return; }
    $<HTMLButtonElement>('q-privacy').disabled = true;
    say('Going to sleep…');
    window.dispatchEvent(new CustomEvent('studio:privacy'));
    const asleep = await control('privacy');
    $<HTMLButtonElement>('q-privacy').disabled = false;
    say(!asleep ? $('cv-note').textContent || "Couldn't put Reachy to sleep."
        : `Privacy Mode is on: Reachy is asleep, and it isn't listening or looking. ${state?.wakeApp === state?.app
            ? 'Push an antenna and hold it for a moment to wake it.' : 'Wake it up on the Reachy tab.'}`);
}

export function initConversation() {
    initWeather();
    $('cv-refresh').onclick = () => void refreshConversation();
    $('cv-install').onclick = async () => {
        const ours = !!installed?.ours;
        const ok = await confirmBox(`${ours ? 'Update' : 'Install'} our conversation app on ${robotName}?\n\n`
            + 'Studio downloads it from GitHub on this computer, backs up the conversation app and its settings '
            + "as they are now (a few MB), then installs it in place of the one there. Your personalities, memory and "
            + 'settings are kept. To go back, press Undo the last update (If something goes wrong).', ours ? 'Update' : 'Install');
        if (!ok) return;
        const job = await task('conversation-install');
        if (job?.state === 'done') { note('Installed. Set the voice server below, then press Start talking.'); await loadState(); }
    };
    $('cv-pollen').onclick = async () => {
        const ok = await confirmBox(`Put Pollen's own conversation app back on ${robotName}?\n\n`
            + "Studio backs up the conversation app first, then puts Pollen's copy back from the robot's factory copy "
            + "(Pollen's package if it has none, which needs internet). Your personalities, memory and settings stay. "
            + 'You can install ours again any time.', "Use Pollen's app");
        if (!ok) return;
        const job = await task('conversation-pollen');
        if (job?.state === 'done') { note("Pollen's conversation app is back."); await refreshConversation(); }
    };
    $('cv-undo').onclick = async () => {
        const last = appBackups[0];
        if (!last) return;
        const ok = await confirmBox(`Put back the conversation app ${last.release || last.version} on ${robotName}, `
            + `with its settings as they were on ${last.created.replace('T', ' at ')}?`, 'Put it back');
        if (!ok) return;
        const job = await task('conversation-undo', { backup: last.name });
        if (job?.state === 'done') { note('The conversation app from before is back.'); await refreshConversation(); }
    };
    $('cv-save').onclick = async () => {
        const job = await task('conversation-settings', { settings: collect() });
        if (job?.state === 'done') note('Saved on the robot.');
    };
    $<HTMLSelectElement>('cv-voiceSource').onchange = showVoiceSource;
    $<HTMLInputElement>('cv-faces').onchange = async () => {
        const on = $<HTMLInputElement>('cv-faces').checked;
        const job = await task(on ? 'faces-on' : 'faces-off');
        if (job?.state !== 'done') { $<HTMLInputElement>('cv-faces').checked = !on; return; }
        if (on) {
            // Recognising people needs the camera: switch it on too, so Reachy can look.
            try {
                await rpc('vision.set', { enabled: true });
                for (const id of ['q-camera', 'cv-camera']) $<HTMLInputElement>(id).checked = true;
            } catch { /* the app isn't running: the camera switch is set when it starts */ }
        }
        note(on ? 'Face recognition is on (and the camera with it). Reachy greets people while it talks on its own.'
            : 'Face recognition is off.');
    };
    // The built-in voice uses Studio's AI and voice settings: when they change, copy them to the robot.
    on(SETTINGS_CHANGED, () => {
        if (!settingsLoaded || busy || !installed?.ours || !backedUp) return;
        if ($<HTMLSelectElement>('cv-voiceSource').value !== 'builtin') return;
        void task('conversation-settings', { settings: collect() }).then((job) => {
            if (job?.state === 'done') note('Your new AI and voice settings are on the robot too.');
        });
    });
    $('cv-start').onclick = () => void control('start');
    $('cv-stop').onclick = () => void control('stop');
    $<HTMLInputElement>('cv-wake').onchange = () => void control('wake', { on: $<HTMLInputElement>('cv-wake').checked });
    $('q-privacy').onclick = () => void privacyMode();
    const awake = () => {
        $('q-privacy-note').textContent = 'Reachy goes to sleep and stops listening and looking until you wake it.';
    };
    window.addEventListener('studio:awake', awake);
    window.addEventListener('studio:talking', (e) => { if ((e as CustomEvent<boolean>).detail) awake(); });
    $('converse').onclick = async () => {
        const stopping = isTalking();
        await control(stopping ? 'stop' : 'start');
        const n = $('cv-note');
        if (n.className === 'error' && n.textContent) {
            window.dispatchEvent(new CustomEvent('studio:notice', { detail: `Talking on its own: ${n.textContent}` }));
        }
    };
    const saveName = async () => {
        for (const f of ['nameMode', 'speakFirst']) $<HTMLInputElement>(`cv-${f}`).checked = $<HTMLInputElement>(`q-cv-${f}`).checked;
        $('q-cv-note').textContent = 'Saving on the robot…';
        const job = await task('conversation-settings', { settings: collect() });
        $('q-cv-note').textContent = job?.state === 'done' ? 'Saved on the robot.' : $('cv-note').textContent || 'Not saved.';
    };
    $('q-cv-nameMode').onchange = $('q-cv-speakFirst').onchange = () => void saveName();
    $<HTMLInputElement>('q-cv-wake').onchange = () => {
        const on = $<HTMLInputElement>('q-cv-wake').checked;
        $<HTMLInputElement>('cv-wake').checked = on;
        void control('wake', { on });
    };
    initCalendars(async () => {
        if (!installed?.ours || !backedUp) return installed?.ours ? NEED_BACKUP : 'Kept in Studio; it goes to the robot once our conversation app is on it.';
        const job = await task('calendars');
        return job?.state === 'done' ? '' : $('cv-note').textContent || 'Kept in Studio, but not on the robot yet.';
    });
    void (async () => {
        const cfg = await api.config().catch(() => null);
        robotId = cfg?.robot?.id ?? null;
        await loadState();
        render();
    })();
    setInterval(() => {
        if (!busy && robotId && !document.hidden && !$('tab-control').classList.contains('hidden')) void loadState().then(render);
    }, 15000);
    on(ROBOTS_CHANGED, () => { if (!busy) void refreshConversation(); }); // renamed: it answers to the new name
    window.addEventListener('studio:tab', (e) => {
        const tab = (e as CustomEvent<string>).detail;
        if (tab === 'conversation') void refreshConversation();
        // Quick settings: a cheap status check; the full check (over SSH) only the first time.
        if (tab === 'quick') void (installed && robotId ? loadState().then(render) : refreshConversation());
    });
}
