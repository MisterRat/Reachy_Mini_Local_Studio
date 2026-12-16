// Robot tab: the live 3D view and the sound-direction readout.
//
// While Studio is connected, the robot already streams its pose (and sound direction)
// about 30 times a second over the video connection; that feeds the view. When that
// stream is quiet (not connected yet, reconnecting), Studio asks the robot over its
// REST API a few times a second instead.

import { api } from './api.js';
import { doaLabel, type PoseState, RobotView } from './robot3d.js';
import { $ } from './ui.js';

const STREAM_FRESH_MS = 1000;
const POLL_MS = 250;

let view: RobotView | null = null;
let loading: Promise<void> | null = null;
let lastStream = 0;
let polling = false;
let streamHasDoa = false;
let lastDoaPoll = 0;
let timer: number | undefined;
let hasRobot = (): boolean => false;

interface FullState {
    head_pose?: { m?: number[] } | null;
    head_joints?: number[] | null;
    body_yaw?: number | null;
    antennas_position?: number[] | null;
    doa?: { angle: number; speech_detected: boolean } | null;
}

/** The daemon's /api/state/full reply, in the view's shape. */
export function fromFullState(s: FullState): PoseState {
    const out: PoseState = {};
    if (s.head_pose?.m?.length === 16) out.head = [...s.head_pose.m];
    if (s.head_joints?.length) out.head_joint_positions = s.head_joints;
    if (typeof s.body_yaw === 'number') out.body_yaw = s.body_yaw;
    if (s.antennas_position?.length === 2) out.antennas = s.antennas_position;
    out.doa = s.doa ?? null;
    return out;
}

function panelOpen(): boolean {
    const box = $<HTMLDetailsElement>('live3d');
    return box.open && !box.classList.contains('hidden') && !$('tab-control').classList.contains('hidden') && !document.hidden;
}

function showSound(doa: PoseState['doa']) {
    const el = $('sound-dir');
    if (!doa || !Number.isFinite(doa.angle)) {
        el.textContent = 'Sound direction: no reading from the microphones';
        el.className = 'hint';
        return;
    }
    const where = doaLabel(doa.angle);
    el.textContent = doa.speech_detected ? `Hearing speech from the ${where}` : `Quiet (last sound from the ${where})`;
    el.className = doa.speech_detected ? 'hint sound-on' : 'hint';
}

function feed(s: PoseState) {
    if ('doa' in s) showSound(s.doa);
    view?.update(s);
}

async function ensureView() {
    if (view || loading) return loading ?? undefined;
    const host = $('robot3d');
    loading = (async () => {
        try {
            const v = new RobotView(host);
            await v.load('assets');
            view = v;
            v.setFaults(faults);
            $('robot3d-msg').textContent = '';
        } catch (e) {
            $('robot3d-msg').textContent = `3D view unavailable: ${(e as Error).message}`;
        } finally {
            loading = null;
        }
    })();
    return loading;
}

async function poll() {
    if (polling || !panelOpen() || !hasRobot()) return;
    const streaming = Date.now() - lastStream < STREAM_FRESH_MS;
    if (streaming) {
        // Older robot software streams the pose but not the sound direction: ask for it now and then.
        if (streamHasDoa || Date.now() - lastDoaPoll < 500) return;
        lastDoaPoll = Date.now();
        polling = true;
        try {
            const d = await api.robot<FullState['doa']>('state/doa');
            showSound(d ?? null);
            view?.update({ doa: d ?? null });
        } catch { /* keep the last reading */ } finally {
            polling = false;
        }
        return;
    }
    polling = true;
    try {
        const s = await api.robot<FullState>('state/full?with_control_mode=false&with_head_joints=true'
            + '&with_doa=true&use_pose_matrix=true');
        if (Date.now() - lastStream >= STREAM_FRESH_MS) feed(fromFullState(s));
    } catch { /* robot offline: keep the last pose */ } finally {
        polling = false;
    }
}

let faults: string[] = [];

/** Model groups to show in red because their motor reports a fault. */
export function showFaults(groups: string[]) {
    faults = groups;
    view?.setFaults(groups);
}

/** Called for every state the robot streams over the live connection. */
export function onRobotState(s: PoseState) {
    lastStream = Date.now();
    streamHasDoa = 'doa' in s && s.doa != null;
    const p: PoseState = {
        head: s.head, antennas: s.antennas, head_joint_positions: s.head_joint_positions, body_yaw: s.body_yaw,
    };
    if (streamHasDoa) p.doa = s.doa;
    feed(p);
}

export function initLive3d(robotConfigured: () => boolean) {
    hasRobot = robotConfigured;
    const box = $<HTMLDetailsElement>('live3d');
    try { if (localStorage.getItem('studio.live3d') === '0') box.open = false; } catch { /* ignore */ }
    box.addEventListener('toggle', () => {
        try { localStorage.setItem('studio.live3d', box.open ? '1' : '0'); } catch { /* ignore */ }
        if (box.open) void ensureView();
    });
    if (box.open && !box.classList.contains('hidden')) void ensureView();
    new MutationObserver(() => { if (box.open && !box.classList.contains('hidden')) void ensureView(); })
        .observe(box, { attributes: true, attributeFilter: ['class'] });
    clearInterval(timer);
    timer = window.setInterval(() => void poll(), POLL_MS);
}
