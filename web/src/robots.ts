/** Robots tab: find robots, keep a list, manage their daemon and access token. */

import { ApiError, api, type BackupList, type Found, type IdleInfo, type Job, type Robot } from './api.js';
import { $, ROBOTS_CHANGED, alertBox, ask, confirmBox, copy, emit, errText, h, on, show } from './ui.js';

let robots: Robot[] = [];
let selected: string | null = null; // robot shown in the detail panel
let jobRunning = false;
// Backups of the robot shown in the detail panel; changes stay blocked until one is verified.
let backupInfo: BackupList | null = null;
const CHANGES = new Set(['fork', 'pollen', 'restore', 'new-token', 'remote', 'delete-backups', 'restore-full']);

export async function refreshRobots(): Promise<Robot[]> {
    const data = await api.robots();
    robots = data.robots;
    if (!selected || !robots.some((r) => r.id === selected)) selected = data.active ?? robots[0]?.id ?? null;
    renderList();
    renderDetail();
    return robots;
}

function renderList() {
    const list = $('robot-list');
    list.innerHTML = '';
    if (!robots.length) {
        list.append(h('p', { className: 'hint' }, 'No robots yet. Use "Find robots on the network", or add one by its address.'));
        return;
    }
    for (const r of robots) {
        const status = h('span', { className: 'pill' }, '…');
        const item = h('button', { type: 'button', className: `item${r.id === selected ? ' selected' : ''}` },
            h('strong', {}, r.name), h('span', { className: 'hint' }, ` ${r.host}`),
            r.active ? h('span', { className: 'pill ok' }, 'controlling') : '', status);
        if (r.connection === 'relay') item.insertBefore(h('span', { className: 'pill' }, 'via relay'), status);
        item.onclick = () => { selected = r.id; renderList(); renderDetail(); };
        list.append(item);
        void api.robotStatus(r.id).then((s) => {
            if (!s.reachable) { status.textContent = 'offline'; status.className = 'pill err'; }
            else if (!s.authorized) { status.textContent = 'needs token'; status.className = 'pill busy'; }
            else { status.textContent = String(s.daemon?.state ?? 'online'); status.className = 'pill ok'; }
        }).catch(() => { status.textContent = '?'; });
    }
}

function renderDetail() {
    const r = robots.find((x) => x.id === selected);
    show($('robot-detail'), !!r);
    if (!r) return;
    $('rd-title').textContent = r.name;
    $<HTMLInputElement>('rd-name').value = r.name;
    $<HTMLInputElement>('rd-host').value = r.host;
    $<HTMLInputElement>('rd-api-port').value = String(r.apiPort);
    $<HTMLInputElement>('rd-sig-port').value = String(r.signalingPort);
    $<HTMLSelectElement>('rd-connection').value = r.connection ?? 'local';
    $<HTMLInputElement>('rd-relay-name').value = r.relayName ?? '';
    $<HTMLButtonElement>('rd-select').disabled = r.active;
    $<HTMLButtonElement>('rd-select').textContent = r.active ? 'Controlling this robot' : 'Control this robot';
    const tok = $<HTMLInputElement>('rd-token');
    tok.type = 'password';
    tok.value = r.tokenSet ? '••••••••••••••••' : '';
    tok.dataset.loaded = '';
    $('rd-token-show').textContent = 'Show';
    show($('backup-select'), false);
    show($('restore-btn'), false);
    $('rd-status').textContent = '';
    void loadIdle(r.id);
    void loadBackups(r.id);
}

// ------------------------------------------------------------ backups on this computer

function backupsReady(): boolean {
    return !!backupInfo && (!backupInfo.required || backupInfo.verified);
}

async function loadBackups(id: string) {
    backupInfo = null;
    $('bk-note').textContent = 'Looking for backups…';
    let info: BackupList;
    try { info = await api.backups(id); } catch (e) { $('bk-note').textContent = errText(e); return; }
    if (selected !== id) return;
    backupInfo = info;
    const sel = $<HTMLSelectElement>('bk-select');
    sel.innerHTML = '';
    for (const b of info.backups) {
        const when = b.created ? b.created.replace('T', ' ').slice(0, 16) : b.name;
        const size = b.bytes ? ` · ${(b.bytes / 1e6).toFixed(0)} MB` : '';
        sel.add(new Option(`${when}${size}${b.verified ? '' : ' · NOT verified'}${b.software ? ` · ${b.software}` : ''}`, b.name));
    }
    const any = info.backups.length > 0;
    show(sel, any);
    show($('bk-restore'), any);
    show($('bk-delete'), any);
    const newest = info.backups.find((b) => b.verified);
    $('bk-note').textContent = !info.required
        ? 'Nothing to back up here: this is the simulator, a Reachy Mini Lite, or a robot reached through your relay (back it up on your home network).'
        : newest
            ? `Last verified backup: ${newest.created?.replace('T', ' ').slice(0, 16)}. Saved in ${info.folder}`
            : 'No backup of this robot on this computer yet. Press "Back up now": nothing else that changes the robot is allowed until it is done. (Takes a few minutes.)';
    setDaemonButtons(!jobRunning);
    $<HTMLButtonElement>('idle-save').disabled = !backupsReady();
}

async function deleteBackup() {
    const name = $<HTMLSelectElement>('bk-select').value;
    if (!selected || !name) return;
    const last = (backupInfo?.backups.filter((b) => b.verified).length ?? 0) <= 1;
    const msg = `Delete the backup ${name} from this computer? It can't be undone.`
        + (last ? '\n\nIt is the only verified backup: Studio will block changes to the robot until you make a new one.' : '');
    if (!(await confirmBox(msg, 'Delete'))) return;
    try { await api.deleteBackup(selected, name); } catch (e) { void alertBox(errText(e)); }
    await loadBackups(selected);
}

// ------------------------------------------------------------ idle behaviours

let idleFor: string | null = null;

function idleStateText(info: IdleInfo): string {
    const st = info.status;
    if (!st) return '';
    const label: Record<string, string> = { off: 'Off', waiting: 'Waiting', moving: 'Moving', paused: 'Paused' };
    return `Now: ${label[st.state] ?? st.state}. ${st.reason}.`.replace('..', '.');
}

async function loadIdle(id: string) {
    idleFor = id;
    $('idle-note').textContent = 'Asking the robot…';
    $('idle-status').textContent = '';
    show($('idle-form'), false);
    let info: IdleInfo;
    try { info = await api.idle(id); } catch (e) { info = { supported: false, reachable: false, detail: errText(e) }; }
    if (idleFor !== id) return; // another robot was picked meanwhile
    if (!info.supported || !info.settings) {
        $('idle-note').textContent = info.detail ?? 'Not available on this robot.';
        return;
    }
    const s = info.settings;
    $<HTMLInputElement>('idle-enabled').checked = s.enabled;
    $<HTMLInputElement>('idle-breathing').checked = s.breathing;
    $<HTMLInputElement>('idle-look').checked = s.look_around;
    $<HTMLInputElement>('idle-antennas').checked = s.antennas;
    $<HTMLSelectElement>('idle-pace').value = s.pace;
    $<HTMLInputElement>('idle-after').value = String(s.start_after_s);
    $<HTMLInputElement>('idle-limit').value = String(s.time_limit_min);
    $('idle-note').textContent = '';
    $('idle-status').textContent = idleStateText(info);
    show($('idle-form'), true);
}

async function saveIdle() {
    if (!selected) return;
    const after = Number($<HTMLInputElement>('idle-after').value);
    const limit = Number($<HTMLInputElement>('idle-limit').value);
    if (!Number.isInteger(after) || after < 5 || after > 3600) {
        $('idle-status').textContent = 'Start after: enter a whole number of seconds from 5 to 3600.';
        return;
    }
    if (!Number.isInteger(limit) || limit < 0 || limit > 1440) {
        $('idle-status').textContent = 'Stop after: enter a whole number of minutes from 0 to 1440.';
        return;
    }
    try {
        await api.saveIdle(selected, {
            enabled: $<HTMLInputElement>('idle-enabled').checked,
            breathing: $<HTMLInputElement>('idle-breathing').checked,
            look_around: $<HTMLInputElement>('idle-look').checked,
            antennas: $<HTMLInputElement>('idle-antennas').checked,
            pace: $<HTMLSelectElement>('idle-pace').value as 'calm' | 'normal' | 'lively',
            start_after_s: after,
            time_limit_min: limit,
        });
        $('idle-status').textContent = 'Saved.';
        // The robot applies new settings on its next step (about a second), so ask again then.
        const id = selected;
        setTimeout(() => void refreshIdleStatus(id), 1500);
    } catch (e) { $('idle-status').textContent = errText(e); }
}

async function refreshIdleStatus(id: string) {
    if (idleFor !== id) return;
    try {
        const info = await api.idle(id);
        if (idleFor === id && info.supported) $('idle-status').textContent = `Saved. ${idleStateText(info)}`;
    } catch { /* keep "Saved." */ }
}

async function tokenValue(): Promise<string | null> {
    const tok = $<HTMLInputElement>('rd-token');
    if (!tok.dataset.loaded && selected) {
        tok.value = (await api.robotToken(selected)).token ?? '';
        tok.dataset.loaded = '1';
    }
    return tok.value || null;
}

// ------------------------------------------------------------ discovery

async function discover() {
    const btn = $<HTMLButtonElement>('discover');
    btn.disabled = true;
    btn.textContent = 'Searching…';
    $('discover-note').textContent = 'Looking for Reachy Minis on your network (takes a few seconds)…';
    const found = $('found');
    found.innerHTML = '';
    try {
        const { found: hits } = await api.discover();
        $('discover-note').textContent = hits.length
            ? `Found ${hits.length} robot${hits.length > 1 ? 's' : ''}.`
            : 'No robot found. Check it is switched on and on the same network, or add it by its address.';
        for (const f of hits) found.append(foundItem(f));
    } catch (e) {
        $('discover-note').textContent = `Search failed: ${errText(e)}`;
    } finally {
        btn.disabled = false;
        btn.textContent = 'Find robots on the network';
    }
}

function foundItem(f: Found): HTMLElement {
    const access = f.access === 'token' ? 'protected by a token' : f.access === 'open' ? 'open (no token)' : '';
    const add = h('button', { type: 'button', disabled: f.known }, f.known ? 'Added' : 'Add');
    add.onclick = async () => {
        let token: string | undefined;
        if (f.access === 'token') {
            token = (await ask(`${f.name} needs its access token. Paste it here (or leave empty and add it later):`)) || undefined;
        }
        try {
            const r = await api.addRobot({ name: f.name, host: f.host, apiPort: f.api_port, ...(token ? { token } : {}) });
            add.disabled = true;
            add.textContent = 'Added';
            selected = r.id;
            await afterChange();
        } catch (e) { void alertBox(errText(e)); }
    };
    return h('div', { className: 'item found' },
        h('strong', {}, f.name), h('span', { className: 'hint' }, ` ${f.host}`),
        f.version ? h('span', { className: 'hint' }, ` · v${f.version}`) : '',
        access ? h('span', { className: 'hint' }, ` · ${access}`) : '', h('span', { className: 'spacer' }), add);
}

async function addManual() {
    const host = (await ask('Robot address (IP or hostname, e.g. 192.168.1.42 or reachy-mini.local):'))?.trim();
    if (!host) return;
    try {
        const r = await api.addRobot({ host, name: host });
        selected = r.id;
        await afterChange();
    } catch (e) { void alertBox(errText(e)); }
}

async function afterChange() {
    emit(ROBOTS_CHANGED); // this tab refreshes too (listener below)
}

// ------------------------------------------------------------ daemon jobs

const CONFIRM: Record<string, string> = {
    fork: 'Install the local-first daemon on this robot?\n\nA backup of the current one is made first, and it rolls back by itself if the robot does not come back. The robot restarts (about a minute).',
    pollen: "Go back to Pollen's official daemon? (A backup of the current one is made first.)",
    restore: 'Roll back to the selected backup? The robot restarts.',
    'new-token': 'Make a new access token? Other apps using the old token will need the new one.',
    'delete-backups': 'Delete all daemon copies on the robot except the newest one? (Backups on this computer are kept.)',
    'restore-full': 'Restore the robot exactly as it was in the selected backup?\n\nA fresh backup of the robot as it is now is made first. Its software, settings, files and Wi-Fi networks are replaced, and its daemon restarts (a few minutes).',
    remote: 'Set up remote access on this robot, as chosen in Settings (Use your robots from anywhere)?\n\nThe robot restarts its daemon (about a minute). Do this while you are on the same network as the robot.',
};

async function runDaemon(action: string) {
    if (!selected || jobRunning) return;
    if (CONFIRM[action] && !(await confirmBox(CONFIRM[action], 'Go ahead'))) return;
    const body: Record<string, unknown> = {
        action, sshUser: $<HTMLInputElement>('ssh-user').value, sshPassword: $<HTMLInputElement>('ssh-pass').value,
    };
    if (action === 'restore') body.backup = $<HTMLSelectElement>('backup-select').value;
    if (action === 'restore-full') body.backup = $<HTMLSelectElement>('bk-select').value;
    let jobId: string;
    try {
        jobId = (await api.daemon(selected, body)).job;
    } catch (e) {
        void alertBox(e instanceof ApiError && e.status === 409 && !/backup/i.test(errText(e))
            ? 'Another robot task is still running.' : errText(e));
        return;
    }
    jobRunning = true;
    setDaemonButtons(false);
    show($('job'), true);
    $('job-log').textContent = '';
    let since = 0;
    let job: Job;
    try {
        for (;;) {
            job = await api.job(jobId, since);
            since = job.next;
            $('job-title').textContent = job.title;
            const state = $('job-state');
            state.textContent = job.state === 'running' ? 'working…' : job.state === 'done' ? 'done' : 'failed';
            state.className = `pill ${job.state === 'running' ? 'busy' : job.state === 'done' ? 'ok' : 'err'}`;
            if (job.lines.length) {
                const log = $('job-log');
                log.textContent += job.lines.join('\n') + '\n';
                log.scrollTop = log.scrollHeight;
            }
            if (job.state !== 'running') break;
            await new Promise((r) => setTimeout(r, 700));
        }
        if (job.error) $('job-log').textContent += `\nError: ${job.error}\n`;
        handleResult(action, job.result);
    } finally {
        jobRunning = false;
        setDaemonButtons(true);
        if (selected) await loadBackups(selected);
        await afterChange();
    }
}

function handleResult(action: string, result: Record<string, unknown> | null) {
    if (!result) return;
    if (action === 'backups') {
        const backups = (result.backups as Array<{ path: string; name: string; installed: string }>) ?? [];
        const sel = $<HTMLSelectElement>('backup-select');
        sel.innerHTML = '';
        for (const b of backups) sel.add(new Option(`${b.name} — ${b.installed}`, b.path));
        show(sel, backups.length > 0);
        show($('restore-btn'), backups.length > 0);
        if (!backups.length) $('job-log').textContent += 'No daemon copies on the robot.\n';
    }
    if (typeof result.backup === 'string') {
        $('job-log').textContent += `\nBackup ${result.backup} is saved on this computer and verified.\n`;
    }
    if (typeof result.token === 'string') {
        $('job-log').textContent += result.new
            ? '\nA new access token was made and saved in Studio (Copy it from "Access token" above).\n'
            : '\nThe access token is saved in Studio.\n';
    }
}

function setDaemonButtons(enabled: boolean) {
    const ready = backupsReady();
    document.querySelectorAll<HTMLButtonElement>('[data-daemon]').forEach((b) => {
        const blocked = CHANGES.has(b.dataset.daemon!) && b.dataset.daemon !== 'restore-full' && !ready;
        b.disabled = !enabled || blocked;
        b.title = blocked ? 'Back up the robot first (Backups on this computer)' : '';
    });
}

// ------------------------------------------------------------ wiring

async function relayRobots() {
    const note = $('discover-note');
    const found = $('found');
    found.innerHTML = '';
    note.textContent = 'Asking your relay…';
    try {
        const { robots: online } = await api.remoteRobots();
        note.textContent = online.length ? `${online.length} robot${online.length > 1 ? 's' : ''} online on your relay.`
            : 'No robot is online on your relay. Set up remote access on the robot first (on your home network).';
        for (const o of online) {
            const known = robots.find((r) => r.connection === 'relay' && (r.relayName || 'reachy_mini') === o.name);
            const add = h('button', { type: 'button', disabled: !!known }, known ? 'Added' : 'Add');
            add.onclick = async () => {
                const r = await api.addRobot({ name: o.name, host: 'relay', connection: 'relay', relayName: o.name });
                selected = r.id;
                emit(ROBOTS_CHANGED);
            };
            found.append(h('div', { className: 'item found' }, h('strong', {}, o.name),
                h('span', { className: 'hint' }, o.busy ? ` · in use by ${o.activeApp ?? 'another app'}` : ' · free'),
                o.commands ? '' : h('span', { className: 'hint' }, ' · video only'),
                h('span', { className: 'spacer' }), add));
        }
    } catch (e) {
        note.textContent = errText(e);
    }
}

export function showRelayButton(mode: string) {
    show($('relay-robots'), mode !== 'off');
}

export function initRobots() {
    $('relay-robots').onclick = () => void relayRobots();
    $('discover').onclick = () => void discover();
    $('idle-save').onclick = () => void saveIdle();
    $('bk-delete').onclick = () => void deleteBackup();
    $('add-manual').onclick = () => void addManual();
    $('rd-save').onclick = async () => {
        if (!selected) return;
        try {
            await api.updateRobot(selected, {
                name: $<HTMLInputElement>('rd-name').value.trim(),
                host: $<HTMLInputElement>('rd-host').value.trim(),
                apiPort: Number($<HTMLInputElement>('rd-api-port').value),
                signalingPort: Number($<HTMLInputElement>('rd-sig-port').value),
                connection: $<HTMLSelectElement>('rd-connection').value as 'local' | 'relay',
                relayName: $<HTMLInputElement>('rd-relay-name').value.trim(),
            });
            await afterChange();
            $('rd-status').textContent = 'Saved.';
        } catch (e) { $('rd-status').textContent = errText(e); }
    };
    $('rd-select').onclick = async () => {
        if (!selected) return;
        await api.selectRobot(selected);
        await afterChange();
    };
    $('rd-remove').onclick = async () => {
        const r = robots.find((x) => x.id === selected);
        if (!r || !(await confirmBox(`Remove ${r.name} from Studio? (Nothing changes on the robot.)`, 'Remove'))) return;
        await api.removeRobot(r.id);
        selected = null;
        await afterChange();
    };
    $('rd-token-show').onclick = async () => {
        const tok = $<HTMLInputElement>('rd-token');
        if (tok.type === 'password') {
            await tokenValue();
            tok.type = 'text';
            $('rd-token-show').textContent = 'Hide';
        } else {
            tok.type = 'password';
            $('rd-token-show').textContent = 'Show';
        }
    };
    $('rd-token-copy').onclick = async () => {
        const t = await tokenValue();
        if (t) await copy(t, $('rd-token-copy'));
    };
    $('rd-token-edit').onclick = async () => {
        if (!selected) return;
        const t = await ask("Paste the robot's access token (leave empty to forget the saved one):");
        if (t === null) return;
        await api.updateRobot(selected, { token: t.trim() || null });
        await afterChange();
    };
    document.querySelectorAll<HTMLButtonElement>('[data-daemon]').forEach((b) => {
        b.onclick = () => void runDaemon(b.dataset.daemon!);
    });
    on(ROBOTS_CHANGED, () => { if (!jobRunning) void refreshRobots(); });
}
