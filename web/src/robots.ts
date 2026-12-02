/** Robots tab: find robots, keep a list, manage their daemon and access token. */

import { ApiError, api, type Found, type Job, type Robot } from './api.js';
import { $, ROBOTS_CHANGED, alertBox, ask, confirmBox, copy, emit, errText, h, on, show } from './ui.js';

let robots: Robot[] = [];
let selected: string | null = null; // robot shown in the detail panel
let jobRunning = false;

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
    'delete-backups': 'Delete all backups except the newest one?',
};

async function runDaemon(action: string) {
    if (!selected || jobRunning) return;
    if (CONFIRM[action] && !(await confirmBox(CONFIRM[action], 'Go ahead'))) return;
    const body: Record<string, unknown> = {
        action, sshUser: $<HTMLInputElement>('ssh-user').value, sshPassword: $<HTMLInputElement>('ssh-pass').value,
    };
    if (action === 'restore') body.backup = $<HTMLSelectElement>('backup-select').value;
    let jobId: string;
    try {
        jobId = (await api.daemon(selected, body)).job;
    } catch (e) {
        void alertBox(e instanceof ApiError && e.status === 409 ? 'Another robot task is still running.' : errText(e));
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
        if (!backups.length) $('job-log').textContent += 'No backups on the robot.\n';
    }
    if (typeof result.token === 'string') {
        $('job-log').textContent += result.new
            ? '\nA new access token was made and saved in Studio (Copy it from "Access token" above).\n'
            : '\nThe access token is saved in Studio.\n';
    }
}

function setDaemonButtons(enabled: boolean) {
    document.querySelectorAll<HTMLButtonElement>('[data-daemon]').forEach((b) => { b.disabled = !enabled; });
}

// ------------------------------------------------------------ wiring

export function initRobots() {
    $('discover').onclick = () => void discover();
    $('add-manual').onclick = () => void addManual();
    $('rd-save').onclick = async () => {
        if (!selected) return;
        try {
            await api.updateRobot(selected, {
                name: $<HTMLInputElement>('rd-name').value.trim(),
                host: $<HTMLInputElement>('rd-host').value.trim(),
                apiPort: Number($<HTMLInputElement>('rd-api-port').value),
                signalingPort: Number($<HTMLInputElement>('rd-sig-port').value),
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
