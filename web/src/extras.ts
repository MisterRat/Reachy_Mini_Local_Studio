// Things Pollen's apps have that Studio now has too:
//   Reachy tab:      expressions and dances, motor problems (also red in the 3D view)
//   Quick settings:  face tracking, head movement while talking, microphone level,
//                    test sound, custom sounds, rename, restart the robot software,
//                    "update ready" for the robot software and the conversation app.

import { api, type RobotHealth, type StudioConfig } from './api.js';
import { groupLabel, groupMoves, pickTake } from './expressions.js';
import { showFaults } from './live3d.js';
import { $, ROBOTS_CHANGED, confirmBox, errText, h, on, show, showTab } from './ui.js';

export const EMOTIONS = 'pollen-robotics/reachy-mini-emotions-library';

let cfg: StudioConfig | null = null;
const robotId = () => cfg?.robot?.id ?? null;
const store = {
    get: (k: string) => { try { return localStorage.getItem(`studio.${k}`); } catch { return null; } },
    set: (k: string, v: string) => { try { localStorage.setItem(`studio.${k}`, v); } catch { /* ignore */ } },
};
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

/** Face tracking and head movement while talking: the robot has no "is it on?" call, so Studio remembers. */
const SWITCHES = [
    { id: 'opt-tracking', key: 'tracking', on: 'media/tracking/enable', off: 'media/tracking/disable' },
    { id: 'opt-wobble', key: 'wobble', on: 'media/wobbling/enable', off: 'media/wobbling/disable' },
] as const;

async function applySwitch(sw: typeof SWITCHES[number], wanted: boolean, quiet = false) {
    try {
        const r = await api.robot<{ status?: string; enabled?: boolean }>(wanted ? sw.on : sw.off, {});
        if (wanted && r.enabled === false) throw new Error("this robot can't do that (no camera or face detector)");
        if (!quiet) $('moves-switch-note').textContent = '';
    } catch (e) {
        if (!quiet) $('moves-switch-note').textContent = `Couldn't change it: ${errText(e)}`;
        if (!quiet) $<HTMLInputElement>(sw.id).checked = !wanted;
        return;
    }
    store.set(`${sw.key}.${robotId()}`, wanted ? '1' : '0');
}

/** The robot forgets these when its software restarts: put back what the user chose. */
async function restoreSwitches() {
    for (const sw of SWITCHES) {
        const saved = store.get(`${sw.key}.${robotId()}`);
        $<HTMLInputElement>(sw.id).checked = saved === '1';
        if (saved === '1') await applySwitch(sw, true, true);
    }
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
        sel.title = 'Needs our latest robot software (Settings, Robots)';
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

async function loadSounds() {
    const list = $('sounds-list');
    let files: string[] = [];
    try {
        files = (await api.robot<{ files: string[] }>('media/sounds')).files;
    } catch (e) {
        list.replaceChildren(h('p', { className: 'hint', textContent: `Couldn't list the sounds: ${errText(e)}` }));
        return;
    }
    list.replaceChildren(...(files.length ? files.map((f) => h('div', { className: 'item' },
        h('span', { textContent: f }), h('div', { className: 'spacer' }),
        h('button', { type: 'button', className: 'secondary small', textContent: 'Play',
            onclick: () => void api.robot('media/play_sound', { file: f }).catch((e) => soundNote(errText(e))) }),
        h('button', { type: 'button', className: 'secondary small danger', textContent: 'Delete',
            onclick: async () => {
                try { await api.robotCall('DELETE', `media/sounds/${encodeURIComponent(f)}`); } catch (e) { soundNote(errText(e)); }
                void loadSounds();
            } }),
    )) : [h('p', { className: 'hint', textContent: 'No sounds of your own yet.' })]));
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
        return { kind: 'other', text: `${name}: Pollen's${seen.slice(6) ? ` ${seen.slice(7)}` : ''}. Our local-first ${ours} can be installed.` };
    }
    if (seen === ours) return { kind: 'ok', text: `${name}: ${seen}, up to date.` };
    return { kind: 'update', text: `${name}: ${seen}. Update ready: ${ours}.` };
}

function renderVersions() {
    const box = $('versions');
    box.innerHTML = '';
    const r = cfg?.robot;
    let news = false;
    if (r && cfg?.versions) {
        for (const what of ['software', 'conversation'] as const) {
            const st = versionStatus(what, (what === 'software' ? r.softwareRef : r.conversationRelease) ?? '',
                cfg.versions[what]);
            news ||= st.kind === 'update';
            const tab = what === 'software' ? 'robots' : 'conversation';
            const act = st.kind === 'ok' ? null : h('button', {
                type: 'button', className: st.kind === 'update' ? 'small' : 'secondary small',
                textContent: st.kind === 'update' ? 'Update' : st.kind === 'unknown' ? 'Check' : 'Open',
                onclick: () => {
                    showTab(tab);
                    if (st.kind !== 'update') return;
                    // Straight to the install: its own box says what happens and asks first.
                    const btn = document.querySelector<HTMLButtonElement>(
                        what === 'software' ? '[data-daemon="fork"]' : '#cv-install');
                    if (!btn) return;
                    btn.scrollIntoView({ block: 'center' });
                    if (btn.disabled) {
                        btn.classList.add('flash');
                        window.setTimeout(() => btn.classList.remove('flash'), 2500);
                    } else {
                        btn.click();
                    }
                },
            });
            box.append(h('div', { className: `row version ${st.kind}` }, h('span', { textContent: st.text }), ...(act ? [act] : [])));
        }
    }
    document.querySelector('[data-tab=quick]')?.classList.toggle('has-news', news);
}

async function loadName() {
    try {
        $<HTMLInputElement>('robot-name').value = (await api.robot<{ name: string | null }>('daemon/robot-name')).name ?? '';
        $<HTMLButtonElement>('robot-rename').disabled = false;
    } catch {
        $<HTMLInputElement>('robot-name').value = cfg?.robot?.name ?? '';
        $<HTMLButtonElement>('robot-rename').disabled = true;
    }
}

async function refreshQuick() {
    cfg = await api.config().catch(() => cfg);
    renderVersions();
    if (!robotId()) return;
    await Promise.all([loadMic(), loadSounds(), loadName()]);
}

// ------------------------------------------------------------------ wiring

export function initExtras() {
    $('moves-stop').onclick = () => void stopMove();
    $<HTMLDetailsElement>('moves').addEventListener('toggle', () => {
        if ($<HTMLDetailsElement>('moves').open) void loadMoves();
    });

    for (const sw of SWITCHES) {
        $<HTMLInputElement>(sw.id).onchange = () => void applySwitch(sw, $<HTMLInputElement>(sw.id).checked);
    }
    $<HTMLSelectElement>('opt-tracking-rate').onchange = () => void api.robot('media/tracking/rate',
        { rate: $<HTMLSelectElement>('opt-tracking-rate').value })
        .then(() => { $('moves-switch-note').textContent = ''; })
        .catch((e) => { $('moves-switch-note').textContent = `Couldn't change it: ${errText(e)}`; void loadTrackingRate(); });
    const mic = $<HTMLInputElement>('mic');
    mic.oninput = () => { $('mic-value').textContent = `${mic.value}%`; };
    mic.onchange = () => void api.robot('volume/microphone/set', { volume: Number(mic.value) })
        .catch((e) => { $('mic-value').textContent = errText(e); });
    $('test-sound').onclick = () => void api.robot('volume/test-sound', {}).catch((e) => soundNote(errText(e)));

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
    $('sound-stop').onclick = () => void api.robot('media/stop_sound', {}).catch((e) => soundNote(errText(e)));

    $('robot-rename').onclick = async () => {
        const id = robotId();
        const name = $<HTMLInputElement>('robot-name').value.trim();
        if (!id || !name) return;
        try {
            await api.renameRobot(id, name);
            $('robot-name-note').textContent = `Renamed to ${name}.`;
            window.dispatchEvent(new Event(ROBOTS_CHANGED));
        } catch (e) {
            $('robot-name-note').textContent = errText(e);
        }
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
        if ($<HTMLDetailsElement>('moves').open) void loadMoves();
    })();
}
