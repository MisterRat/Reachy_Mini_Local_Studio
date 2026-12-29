// Things Pollen's apps have that Studio now has too:
//   Reachy tab:      expressions and dances, motor problems (also red in the 3D view)
//   Quick settings:  face tracking, head movement while talking, microphone level,
//                    test sound, custom sounds, rename, restart the robot software,
//                    "update ready" for the robot software and the conversation app.

import { prefs } from './prefs.js';
import { saving, isHeld } from './quicksave.js';
import { ApiError, api, type RobotHealth, type StudioConfig, type UpdateInfo } from './api.js';
import { groupLabel, groupMoves, pickTake } from './expressions.js';
import { showFaults } from './live3d.js';
import { HOME_ONLY, lanReason } from './lan.js';
import { $, ROBOTS_CHANGED, alertBox, confirmBox, errText, goto, h, on, sentence, show, showTab, why } from './ui.js';

export const EMOTIONS = 'pollen-robotics/reachy-mini-emotions-library';

let cfg: StudioConfig | null = null;
const robotId = () => cfg?.robot?.id ?? null;
const store = prefs;
const visible = (tab: string) => !document.hidden && !$(`tab-${tab}`).classList.contains('hidden');

// ------------------------------------------------------------------ expressions and dances

let lastMove: string | null = null;
let movesFor: string | null = null;

async function loadMoves() {
    const id = robotId();
    if (!id || movesFor === id) return;
    movesFor = id;
    const note = $('moves-note');
    const el = $('moves-emotions');
    note.textContent = 'Loading…';
    el.innerHTML = '';
    try {
        const groups = groupMoves(await api.robot<string[]>(`move/recorded-move-datasets/list/${EMOTIONS}`));
        // One button per feeling; each press plays a random take of it.
        for (const [key, takes] of groups) {
            el.append(h('button', {
                type: 'button', className: 'chip', textContent: groupLabel(key),
                onclick: () => void playMove(EMOTIONS, key, takes),
            }));
        }
        note.textContent = groups.size ? '' : "This robot's expressions library is empty.";
    } catch {
        movesFor = null; // try again later, e.g. once the robot is reachable
        note.textContent = "This robot doesn't have Pollen's expressions library (it comes with its software).";
    }
}

async function playMove(dataset: string, key: string, takes: string[]) {
    const name = pickTake(takes);
    if (!name) return;
    try {
        const r = await api.robot<{ uuid: string }>(`move/play/recorded-move-dataset/${dataset}/${encodeURIComponent(name)}`, {});
        lastMove = r.uuid;
        $('moves-note').textContent = `${groupLabel(key)}…`;
    } catch (e) {
        $('moves-note').textContent = errText(e);
    }
}

async function stopMove() {
    try {
        if (lastMove) await api.robot('move/stop', { uuid: lastMove });
        else {
            const running = await api.robot<Array<{ uuid: string }>>('move/running');
            for (const m of running) await api.robot('move/stop', { uuid: m.uuid });
        }
        lastMove = null;
        $('moves-note').textContent = 'Stopped.';
    } catch (e) {
        $('moves-note').textContent = errText(e);
    }
}

// ------------------------------------------------------------------ motor problems

const MOTOR_NAMES: Record<string, string> = {
    body_rotation: 'body motor', right_antenna: 'right antenna', left_antenna: 'left antenna',
    stewart_1: 'head motor 1', stewart_2: 'head motor 2', stewart_3: 'head motor 3',
    stewart_4: 'head motor 4', stewart_5: 'head motor 5', stewart_6: 'head motor 6',
};

/** The 3D model's group for each motor. */
export function motorGroup(motor: string): string | null {
    if (motor === 'body_rotation') return 'body';
    if (motor === 'right_antenna') return 'antenna_right';
    if (motor === 'left_antenna') return 'antenna_left';
    const m = /^stewart_(\d)$/.exec(motor);
    return m ? `horn_${m[1]}` : null;
}

/** One line for the Reachy tab, or '' when all is well. */
export function healthText(hl: RobotHealth): string {
    const parts: string[] = [];
    for (const [motor, errors] of Object.entries(hl.motors)) {
        parts.push(`${MOTOR_NAMES[motor] ?? motor}: ${errors.map((e) => e.replace(/ Error$/, '').toLowerCase()).join(', ') || 'fault'}`);
    }
    if (hl.error) parts.unshift(hl.error);
    return parts.length ? `Problem: ${parts.join(' · ')}` : '';
}

async function checkHealth() {
    const id = robotId();
    const el = $('health');
    if (!id) { show(el, false); showFaults([]); return; }
    try {
        const hl = await api.health(id);
        const text = hl.reachable ? healthText(hl) : '';
        el.textContent = text;
        show(el, !!text);
        showFaults(Object.keys(hl.motors).map(motorGroup).filter((g): g is string => !!g));
    } catch { /* keep the last answer */ }
}

// ------------------------------------------------------------------ Quick settings: moves, sound, sounds

/** Face tracking: the robot has no "is it on?" call, so Studio remembers. */
const SWITCHES = [
    { id: 'opt-tracking', key: 'tracking', on: 'media/tracking/enable', off: 'media/tracking/disable' },
] as const;

/** Returns what went wrong, or nothing. */
async function applySwitch(sw: typeof SWITCHES[number], wanted: boolean, quiet = false): Promise<string> {
    try {
        const r = await api.robot<{ status?: string; enabled?: boolean }>(wanted ? sw.on : sw.off, {});
        if (wanted && r.enabled === false) throw new Error("this robot can't do that (no camera or face detector)");
    } catch (e) {
        if (!quiet) $<HTMLInputElement>(sw.id).checked = !wanted;
        return sentence(errText(e));
    }
    return store.set(`${sw.key}.${robotId()}`, wanted ? '1' : '0');
}

/** The robot forgets these when its software restarts: put back what the user chose. */
async function restoreSwitches() {
    for (const sw of SWITCHES) {
        const saved = store.get(`${sw.key}.${robotId()}`);
        if (!isHeld($(sw.id))) $<HTMLInputElement>(sw.id).checked = saved === '1';
        if (saved === '1') await applySwitch(sw, true, true);
    }
}

/** Moving its head while it talks or plays sounds (our robot software; saved on the robot, apps follow it). */
async function loadWobbling() {
    const box = $<HTMLInputElement>('opt-wobble');
    let now: boolean | null = null;
    let old = false;
    try {
        now = (await api.robot<{ enabled: boolean }>('media/wobbling')).enabled;
    } catch (e) {
        old = e instanceof ApiError && e.status === 404;
    }
    if (isHeld(box)) return; // the user's own choice waits for Save
    box.checked = !!now;
    box.disabled = now === null;
    if (now !== null) why('opt-wobble-why');
    else if (old) why('opt-wobble-why', 'Needs the latest robot software: ', goto('update it below', 'quick#versions'), '.');
    else why('opt-wobble-why', "Reachy can't be reached right now.");
}

/** How closely the head follows faces (our robot software; saved on the robot). */
async function loadTrackingRate() {
    const sel = $<HTMLSelectElement>('opt-tracking-rate');
    try {
        sel.value = (await api.robot<{ rate: string }>('media/tracking/rate')).rate;
        sel.disabled = false;
        sel.title = '';
    } catch {
        sel.disabled = true;
        sel.title = "Needs Studio's latest robot software, and the robot switched on";
    }
}

async function loadMic() {
    try {
        const v = (await api.robot<{ volume: number }>('volume/microphone/current')).volume;
        $<HTMLInputElement>('mic').value = String(v);
        $('mic-value').textContent = `${v}%`;
        $<HTMLInputElement>('mic').disabled = false;
    } catch {
        $<HTMLInputElement>('mic').disabled = true;
        $('mic-value').textContent = '–';
    }
}

/** Your own sound files: Quick settings plays them, Settings, Media adds and deletes them. */
async function loadSounds() {
    const hint = (text: string) => [h('p', { className: 'hint', textContent: text })];
    let files: string[] = [];
    try {
        files = (await api.robot<{ files: string[] }>('media/sounds')).files;
    } catch (e) {
        for (const id of ['q-sounds', 'sounds-list']) $(id).replaceChildren(...hint(`Couldn't list the sounds: ${errText(e)}`));
        return;
    }
    const row = (f: string, note: (text: string) => void, ...more: HTMLElement[]) => h('div', { className: 'item' },
        h('span', { textContent: f }), h('div', { className: 'spacer' }),
        h('button', { type: 'button', className: 'secondary small', textContent: 'Play', ariaLabel: `Play ${f}`,
            onclick: () => void api.robot('media/play_sound', { file: f }).then(() => note(''), (e) => note(errText(e))) }),
        h('button', { type: 'button', className: 'secondary small', textContent: 'Stop', ariaLabel: `Stop ${f}`,
            onclick: () => void api.robot('media/stop_sound', {}).then(() => note(''), (e) => note(errText(e))) }),
        ...more);
    const quickNote = (text: string) => { $('q-sounds-note').textContent = text; };
    $('q-sounds').replaceChildren(...(files.length ? files.map((f) => row(f, quickNote))
        : hint('No sounds yet. Add them in Settings, Media.')));
    $('sounds-list').replaceChildren(...(files.length ? files.map((f) => row(f, soundNote,
        h('button', { type: 'button', className: 'secondary small danger', textContent: 'Delete', ariaLabel: `Delete ${f}`,
            onclick: async () => {
                try { await api.robotCall('DELETE', `media/sounds/${encodeURIComponent(f)}`); } catch (e) { soundNote(errText(e)); }
                void loadSounds();
            } }))) : hint('No sounds of your own yet.')));
}

const soundNote = (text: string) => { $('sounds-note').textContent = text; };

// ------------------------------------------------------------------ This robot: name, restart, updates

type Status = { kind: 'ok' | 'update' | 'unknown' | 'other'; text: string };

/** What the robot software / conversation app line says, from what Studio last saw and what it installs. */
export function versionStatus(what: 'software' | 'conversation', seen: string, ours: string): Status {
    const name = what === 'software' ? 'Robot software' : 'Conversation app';
    if (!seen) return { kind: 'unknown', text: `${name}: not checked yet.` };
    if (seen === 'none') return { kind: 'other', text: `${name}: not installed.` };
    if (seen.startsWith('pollen')) {
        return { kind: 'other', text: `${name}: Pollen's${seen.slice(6) ? ` ${seen.slice(7)}` : ''}. Studio's private version, ${ours}, can be installed.` };
    }
    if (seen === ours) return { kind: 'ok', text: `${name}: ${seen}, up to date.` };
    return { kind: 'update', text: `${name}: ${seen}. Update ready: ${ours}.` };
}

/** blocked: there is something to do, but not through the relay. */
type Row = { name: string; text: string; update: boolean; act?: () => void; label?: string; blocked?: boolean };

let reported: { software: string; conversation: string } | null = null;

let checking = false;
let studioUpdate: UpdateInfo | null = null;

const INSTALL: Record<'software' | 'conversation', { action: string; ask: string; label: string }> = {
    software: {
        action: 'fork', label: 'robot software',
        ask: 'Update the robot software?\n\nStudio backs it up first, and it rolls back by itself if the robot '
            + "doesn't come back. The robot restarts (about a minute).",
    },
    conversation: {
        action: 'conversation-install', label: 'conversation app',
        ask: 'Update the conversation app?\n\nStudio backs up the app and its settings first (a few MB). Your '
            + 'personalities, memory and settings are kept. To go back: Settings, Conversation app, Undo the last update.',
    },
};
let installing: { what: 'software' | 'conversation'; line: string } | null = null;

/** Update right here: ask, run the robot job, and show how it goes in the row. */
async function install(what: 'software' | 'conversation') {
    const id = robotId();
    const it = INSTALL[what];
    if (!id || installing || !(await confirmBox(it.ask, 'Update'))) return;
    installing = { what, line: 'Starting…' };
    renderVersions();
    const user = document.getElementById('ssh-user') as HTMLInputElement | null;
    const pass = document.getElementById('ssh-pass') as HTMLInputElement | null;
    try {
        const { job: jobId } = await api.daemon(id, {
            action: it.action, sshUser: user?.value || 'pollen', sshPassword: pass?.value || '',
        });
        let since = 0;
        for (;;) {
            const job = await api.job(jobId, since);
            since = job.next;
            if (job.lines.length) installing = { what, line: job.lines[job.lines.length - 1] ?? '' };
            renderVersions();
            if (job.state === 'failed') throw new Error(job.error?.split('\n')[0] ?? 'The update failed.');
            if (job.state === 'done') break;
            await new Promise((r) => setTimeout(r, 700));
        }
        installing = null;
        cfg = await api.config().catch(() => cfg);
        window.dispatchEvent(new Event(ROBOTS_CHANGED));
    } catch (e) {
        installing = null;
        void alertBox(`Couldn't update the ${it.label}: ${errText(e)}`);
    }
    renderVersions();
}

/** Studio, then the robot software, then the conversation app: each waits for the one before it. */
function renderVersions() {
    const box = $('versions');
    box.innerHTML = '';
    $<HTMLInputElement>('opt-check-updates').checked = checking;
    $<HTMLInputElement>('opt-beta-updates').checked = betas;
    $<HTMLInputElement>('opt-beta-updates').disabled = !checking;
    const rows: Row[] = [];
    const u = studioUpdate;
    const current = u?.current ?? appVersion;
    if (!checking) {
        rows.push({ name: 'Studio', text: `Studio: ${current || '–'}.`, update: false });
    } else if (u && u.ok === false) {
        rows.push({ name: 'Studio', text: `Studio: ${current}. Couldn't check: ${u.error ?? 'no answer'}.`, update: false });
    } else if (u?.available && u.latest) {
        const url = u.url;
        rows.push({ name: 'Studio', text: `Studio: ${current}. Update ready: ${u.latest}${u.beta ? ' (beta)' : ''}.`, update: true,
            act: url ? () => window.open(url, '_blank', 'noopener') : undefined, label: 'Update' });
    } else {
        rows.push({ name: 'Studio', text: u ? `Studio: ${current}, up to date.` : `Studio: ${current}. Checking…`, update: false });
    }
    const r = cfg?.robot;
    if (r && cfg?.versions) {
        for (const what of ['software', 'conversation'] as const) {
            const away = r.connection === 'relay';
            // Through the relay: what the robot said, else what Studio saw last time at home.
            const seen = (away && reported?.[what]) || (what === 'software' ? r.softwareRef : r.conversationRelease) || '';
            const st = versionStatus(what, seen, cfg.versions[what]);
            if (away) {
                rows.push({
                    name: what, update: st.kind === 'update', label: 'Update', blocked: st.kind !== 'ok',
                    act: st.kind === 'ok' ? undefined : () => {},
                    text: st.kind === 'unknown' ? `${what === 'software' ? 'Robot software' : 'Conversation app'}: `
                        + "its version can't be seen through your relay." : st.text,
                });
                continue;
            }
            rows.push({
                name: what, text: st.text, update: st.kind === 'update',
                act: st.kind === 'ok' ? undefined : st.kind === 'update' ? () => void install(what)
                    : () => showTab(what === 'software' ? 'robots#rd-advanced' : 'conversation'),
                label: st.kind === 'update' ? 'Update' : st.kind === 'unknown' ? 'Check' : 'Open',
            });
        }
    }
    let waitFor = '';
    for (const row of rows) {
        const off = !checking || !!waitFor || !!installing || !!row.blocked;
        let text = checking && waitFor && row.update ? `${row.text} Update ${waitFor} first.` : row.text;
        if (installing && installing.what === row.name) text = `Updating… ${installing.line}`;
        const btn = row.act ? h('button', {
            type: 'button', className: row.update ? 'small' : 'secondary small', textContent: row.label ?? 'Open',
            disabled: off, title: row.blocked ? HOME_ONLY : '', onclick: row.act,
        }) : null;
        box.append(h('div', { className: `row version ${row.update ? 'update' : 'ok'}${off ? ' greyed' : ''}` },
            h('span', { textContent: text }), ...(btn ? [btn] : [])));
        if (checking && row.update && !row.blocked && !waitFor) waitFor = row.name === 'Studio' ? 'Studio' : 'the robot software';
    }
    if (rows.some((x) => x.blocked)) box.append(h('p', { className: 'hint why' }, ...lanReason('active', 'Updates install')));
    document.querySelector('[data-tab=quick]')?.classList.toggle('has-news', checking && rows.some((x) => x.update && !x.blocked));
}

let appVersion = '';
let betas = false;

async function loadUpdateChecks() {
    try {
        const [settings, app] = await Promise.all([api.settings(), api.app()]);
        const saved = settings as unknown as { check_updates?: boolean; beta_updates?: boolean };
        checking = !!saved.check_updates;
        betas = !!saved.beta_updates;
        appVersion = app.version;
        studioUpdate = checking ? (app.update ?? null) : null;
        if (checking && !studioUpdate) studioUpdate = await api.checkUpdate().catch(() => null);
    } catch { /* shown as it was */ }
    renderVersions();
}

async function refreshQuick() {
    cfg = await api.config().catch(() => cfg);
    reported = cfg?.robot?.connection === 'relay' ? await api.installed() : null;
    renderVersions();
    if (!robotId()) return;
    await Promise.all([loadMic(), loadSounds(), loadWobbling()]);
}

// ------------------------------------------------------------------ wiring

export function initExtras() {
    $('moves-stop').onclick = () => void stopMove();
    const changed = async () => {
        checking = $<HTMLInputElement>('opt-check-updates').checked;
        betas = $<HTMLInputElement>('opt-beta-updates').checked;
        studioUpdate = null;
        renderVersions();
        try {
            await api.saveSettings({ check_updates: checking, beta_updates: betas });
            if (checking) studioUpdate = await api.checkUpdate();
        } catch { /* the row says it couldn't check */ }
        renderVersions();
    };
    $<HTMLInputElement>('opt-check-updates').onchange = changed;
    $<HTMLInputElement>('opt-beta-updates').onchange = changed;
    void loadUpdateChecks();
    $<HTMLDetailsElement>('moves').addEventListener('toggle', () => {
        if ($<HTMLDetailsElement>('moves').open) void loadMoves();
    });

    for (const sw of SWITCHES) {
        $<HTMLInputElement>(sw.id).onchange = () => saving(applySwitch(sw, $<HTMLInputElement>(sw.id).checked));
    }
    $<HTMLInputElement>('opt-wobble').onchange = () => saving(api.robot('media/wobbling',
        { enabled: $<HTMLInputElement>('opt-wobble').checked })
        .then(() => '', (e) => { void loadWobbling(); return sentence(errText(e)); }));
    $<HTMLSelectElement>('opt-tracking-rate').onchange = () => void api.robot('media/tracking/rate',
        { rate: $<HTMLSelectElement>('opt-tracking-rate').value })
        .then(() => { $('tracking-rate-note').textContent = 'Saved.'; })
        .catch((e) => { $('tracking-rate-note').textContent = `Couldn't change it: ${errText(e)}`; void loadTrackingRate(); });
    const mic = $<HTMLInputElement>('mic');
    mic.oninput = () => { $('mic-value').textContent = `${mic.value}%`; };
    mic.onchange = () => void api.robot('volume/microphone/set', { volume: Number(mic.value) })
        .catch((e) => { $('mic-value').textContent = errText(e); });
    $('test-sound').onclick = () => void api.robot('volume/test-sound', {}).catch((e) => { $('voice-speed-note').textContent = errText(e); });

    const upload = $<HTMLInputElement>('sound-file');
    $('sound-add').onclick = () => upload.click();
    upload.onchange = async () => {
        const f = upload.files?.[0];
        upload.value = '';
        if (!f) return;
        soundNote(`Sending ${f.name}…`);
        try {
            await api.robotUpload('media/sounds/upload', f);
            soundNote(`${f.name} is on the robot.`);
        } catch (e) {
            soundNote(`Couldn't add it: ${errText(e)}`);
        }
        void loadSounds();
    };

    $('robot-restart').onclick = async () => {
        if (!(await confirmBox('Restart the robot software? Reachy stops what it is doing and is back in about half a minute.', 'Restart'))) return;
        try {
            await api.robot('daemon/restart', {});
            $('robot-name-note').textContent = 'Restarting the robot software… back in about 30 seconds.';
            setTimeout(() => void restoreSwitches(), 35000);
        } catch (e) {
            $('robot-name-note').textContent = errText(e);
        }
    };

    window.addEventListener('studio:tab', (e) => {
        const tab = (e as CustomEvent<string>).detail;
        if (tab === 'quick') void refreshQuick();
        if (tab === 'media') void loadSounds();
        if (tab === 'control') void checkHealth();
    });
    on(ROBOTS_CHANGED, () => {
        movesFor = null;
        void (async () => {
            cfg = await api.config().catch(() => cfg);
            renderVersions();
            void checkHealth();
            void restoreSwitches();
            void loadTrackingRate();
            void loadWobbling();
            if ($<HTMLDetailsElement>('moves').open) void loadMoves();
        })();
    });
    window.setInterval(() => { if (visible('control')) void checkHealth(); }, 20000);

    void (async () => {
        cfg = await api.config().catch(() => null);
        renderVersions();
        if (!robotId()) return;
        void checkHealth();
        void restoreSwitches();
        void loadTrackingRate();
        void loadWobbling();
        if ($<HTMLDetailsElement>('moves').open) void loadMoves();
    })();
}
