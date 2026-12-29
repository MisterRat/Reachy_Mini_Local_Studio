/** Robots tab: find robots, keep a list, manage their daemon and access token. */

import { ApiError, api, type BackupList, type IdleInfo, type IdleSettings, type Job, type Robot, type WifiStatus } from './api.js';
import { openWizard } from './wizard.js';
import { HOME_ONLY, setLan, viaRelay } from './lan.js';
import { $, alertBox, ask, confirmBox, copy, emit, errText, h, lostTrack, on, ROBOTS_CHANGED, show, working } from './ui.js';

let robots: Robot[] = [];
let selected: string | null = null; // robot shown in the detail panel
let jobRunning = false;
// Backups of the robot shown in the detail panel; changes stay blocked until one is verified.
let backupInfo: BackupList | null = null;
const CHANGES = new Set(['fork', 'pollen', 'restore', 'new-token', 'remote', 'delete-backups', 'restore-full', 'ssh-password']);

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
        list.append(h('p', { className: 'hint' }, 'No robots yet. Press "Set up a robot": Studio finds it, connects and backs it up.'));
        return;
    }
    for (const r of robots) {
        const status = h('span', { className: 'pill' }, '…');
        const remove = h('button', { type: 'button', className: 'secondary small danger', title: `Remove ${r.name} from Studio` }, 'Remove');
        remove.onclick = (e) => { e.stopPropagation(); void removeRobot(r); };
        const item = h('div', { className: `item${r.id === selected ? ' selected' : ''}`, role: 'button', tabIndex: 0 },
            h('strong', {}, r.name), h('span', { className: 'hint' }, ` ${r.host}`),
            r.active ? h('span', { className: 'pill ok' }, 'controlling') : '', status, remove);
        if (r.connection === 'relay' || r.viaRelay) item.insertBefore(h('span', { className: 'pill' }, 'via relay'), status);
        item.onclick = () => { selected = r.id; renderList(); renderDetail(); };
        item.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); item.click(); } };
        list.append(item);
        void api.robotStatus(r.id).then((s) => {
            if (!s.reachable) { status.textContent = 'offline'; status.className = 'pill err'; }
            else if (!s.authorized) { status.textContent = 'needs token'; status.className = 'pill busy'; }
            else { status.textContent = String(s.daemon?.state ?? 'online'); status.className = 'pill ok'; }
        }).catch(() => { status.textContent = '?'; });
    }
}

let sshFor: string | null = null; // whose password the sign-in boxes are for

function renderSignIn(r: Robot) {
    if (sshFor !== r.id) {
        sshFor = r.id;
        for (const id of ['ssh-pass', 'ssh-new', 'ssh-new2']) $<HTMLInputElement>(id).value = '';
        $('ssh-new-note').textContent = '';
    }
    $<HTMLInputElement>('ssh-pass').placeholder = r.sshSaved ? 'saved on this computer' : "Pollen's default (root)";
    $('ssh-note').textContent = r.sshDefault
        ? "This robot still has Pollen's default password, so anyone on your network can sign in to it. Change it below."
        : r.sshSaved ? "This robot has its own password, saved with this computer's passwords." : '';
    $('ssh-note').className = r.sshDefault ? 'hint warn' : 'hint';
    $<HTMLButtonElement>('ssh-trust').disabled = !r.sshKnown;
    $('ssh-trust').title = viaRelay('selected') ? HOME_ONLY : r.sshKnown
        ? 'After resetting, reflashing or replacing the robot: forget its identity and its saved password'
        : 'Studio remembers the robot the next time it signs in';
}

let boxesFor: string | null = null;

/** Fill a box, unless someone typed in it since it was last filled in for this robot. */
function fillBox(id: string, value: string) {
    const box = $<HTMLInputElement | HTMLSelectElement>(id);
    if (boxesFor === selected && box.dataset.filled !== undefined && box.value !== box.dataset.filled) return;
    box.value = value;
    box.dataset.filled = box.value;
}
/** What is in the box was just saved: show from now on what Studio has. */
const savedBox = (...ids: string[]) => ids.forEach((id) => { $<HTMLInputElement>(id).dataset.filled = $<HTMLInputElement>(id).value; });

function renderDetail() {
    const r = robots.find((x) => x.id === selected);
    show($('robot-detail'), !!r);
    if (!r) return;
    setLan('selected', r.connection === 'relay' || !!r.viaRelay, r.connection === 'relay');
    renderSignIn(r);
    $('rd-title').textContent = r.name;
    if (wifiLoaded.id !== r.id || Date.now() - wifiLoaded.at > 60_000) void loadWifi(r);
    fillBox('rd-name', r.name);
    fillBox('rd-host', r.host);
    fillBox('rd-api-port', String(r.apiPort));
    fillBox('rd-sig-port', String(r.signalingPort));
    fillBox('rd-connection', r.connection ?? 'local');
    boxesFor = r.id;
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

// ------------------------------------------------------------ Wi-Fi

// Reading the Wi-Fi signs in over SSH: not on every redraw.
let wifiLoaded = { id: '', at: 0 };

function renderWifi(w: WifiStatus) {
    if (w.hotspot) {
        $('wifi-now').textContent = 'On its own hotspot, not on your Wi-Fi. Move it to your network below.';
        $<HTMLDetailsElement>('wifi-change').open = true;
        $<HTMLInputElement>('wifi-ps').disabled = true;
        $('wifi-ps-note').textContent = 'For your Wi-Fi network, not for the hotspot.';
        return;
    }
    const band = w.frequency ? (parseInt(w.frequency, 10) >= 5000 ? '5 GHz' : '2.4 GHz') : '';
    $('wifi-now').textContent = `On ${w.network}${w.signal != null ? `, signal ${w.signal}%` : ''}`
        + `${w.channel ? `, channel ${w.channel}` : ''}${band ? ` (${band})` : ''}.`;
    const ps = $<HTMLInputElement>('wifi-ps');
    ps.checked = w.powerSave;
    ps.disabled = jobRunning;
    $('wifi-ps-note').textContent = `Now ${w.powerSave ? 'on' : 'off'}${w.driver === null ? '' : ', as the Wi-Fi driver reports'}.`;
}

async function loadWifi(r: Robot, rescan = false) {
    const ps = $<HTMLInputElement>('wifi-ps');
    ps.disabled = true;
    $('wifi-ps-note').textContent = '';
    if (viaRelay('selected')) {
        $('wifi-now').textContent = '';
        return;
    }
    $('wifi-now').textContent = rescan ? $('wifi-now').textContent : "Checking the robot's Wi-Fi…";
    if (rescan) $('wifi-scan-note').textContent = 'Looking (a few seconds)…';
    let now;
    try {
        now = await api.robotWifi(r.id, {
            sshUser: $<HTMLInputElement>('ssh-user').value, sshPassword: $<HTMLInputElement>('ssh-pass').value, rescan,
        });
    } catch (e) {
        $('wifi-now').textContent = errText(e);
        return;
    }
    if (selected !== r.id) return;
    $('wifi-scan-note').textContent = '';
    if (!now.supported || !now.wifi) {
        $('wifi-now').textContent = now.detail ?? "Couldn't read the robot's Wi-Fi.";
        return;
    }
    wifiLoaded = { id: r.id, at: Date.now() };
    renderWifi(now.wifi);
    // Signing in just told Studio about its password: say so now, not at the next refresh.
    void api.robots().then((d) => {
        robots = d.robots;
        const now = robots.find((x) => x.id === r.id);
        if (now && selected === r.id) renderSignIn(now);
    }).catch(() => {});
    const list = $('wifi-list');
    list.innerHTML = '';
    for (const n of now.networks ?? []) {
        const item = h('button', { type: 'button', className: `item${n.inUse ? ' selected' : ''}` },
            h('strong', {}, n.ssid), h('span', { className: 'hint' }, ` ${n.band}, channel ${n.channel}`),
            h('span', { className: `pill ${n.signal >= 60 ? 'ok' : n.signal >= 35 ? 'busy' : 'err'}` }, `${n.signal}%`),
            n.inUse ? h('span', { className: 'pill' }, 'now') : '',
            /WPA3/.test(n.security) && !/WPA2/.test(n.security)
                ? h('span', { className: 'hint' }, ' WPA3 only: may not work with the robot\'s Wi-Fi chip') : '');
        item.onclick = () => { $<HTMLInputElement>('wifi-ssid').value = n.ssid; $<HTMLInputElement>('wifi-pass').focus(); };
        list.append(item);
    }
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

let idleSeen: IdleSettings | null = null;
let idleTyped = false; // changed on the page, not saved yet

async function loadIdle(id: string) {
    if (idleFor !== id) idleTyped = false;
    if (idleTyped) return; // keep what is being chosen
    idleFor = id;
    $('idle-note').textContent = 'Asking the robot…';
    $('idle-status').textContent = '';
    show($('idle-form'), false);
    let info: IdleInfo;
    try { info = await api.idle(id); } catch (e) { info = { supported: false, reachable: false, detail: errText(e) }; }
    if (idleFor !== id || idleTyped) return; // another robot was picked meanwhile
    if (!info.supported || !info.settings) {
        $('idle-note').textContent = info.detail ?? 'Not available on this robot.';
        return;
    }
    const s = info.settings;
    idleSeen = s;
    $<HTMLInputElement>('idle-enabled').checked = s.enabled;
    $<HTMLInputElement>('idle-breathing').checked = s.breathing;
    $<HTMLInputElement>('idle-look').checked = s.look_around;
    $<HTMLInputElement>('idle-antennas').checked = s.antennas;
    // Older robot software has no idle moves: the option only shows when the robot knows it.
    const moves = $<HTMLInputElement>('idle-moves');
    moves.checked = !!s.moves;
    show(moves.closest('label')!, typeof s.moves === 'boolean');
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
            ...(typeof idleSeen?.moves === 'boolean' ? { moves: $<HTMLInputElement>('idle-moves').checked } : {}),
            pace: $<HTMLSelectElement>('idle-pace').value as 'calm' | 'normal' | 'lively',
            start_after_s: after,
            time_limit_min: limit,
        });
        idleTyped = false;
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

async function afterChange() {
    emit(ROBOTS_CHANGED); // this tab refreshes too (listener below)
}

// ------------------------------------------------------------ daemon jobs

const CONFIRM: Record<string, string> = {
    fork: 'Install Studio\'s private robot software on this robot?\n\nA backup of the current one is made first, and it rolls back by itself if the robot does not come back. The robot restarts (about a minute).',
    pollen: "Go back to Pollen's own robot software? (A backup of the current one is made first.)",
    restore: 'Roll back to the selected backup? The robot restarts.',
    'new-token': 'Make a new access token? Other apps using the old token will need the new one.',
    'delete-backups': 'Delete all older versions kept on the robot except the newest one? (Backups on this computer are kept.)',
    'restore-full': 'Restore the robot exactly as it was in the selected backup?\n\nA fresh backup of the robot as it is now is made first. Its software, settings, files and Wi-Fi networks are replaced, and it restarts (a few minutes).',
    'wifi-join': 'Move this robot to the Wi-Fi network you chose?\n\nIt drops off for up to a minute while it switches. If the new network doesn\'t work, it goes back to its current one by itself.',
    'wifi-powersave-off': "Turn Wi-Fi power saving off on this robot?\n\nThe robot reconnects to its Wi-Fi to apply it: a few seconds without Wi-Fi, and the live view reconnects.",
    'wifi-powersave-on': "Turn Wi-Fi power saving back on on this robot?\n\nThe robot reconnects to its Wi-Fi to apply it: a few seconds without Wi-Fi, and the live view reconnects.",
    remote: 'Set up remote access on this robot, as chosen in Settings (Use your robots from anywhere)?\n\nThe robot software restarts (about a minute). Do this while you are on the same network as the robot.',
};

/** A password that is easy to type on another computer: 20 characters without look-alikes, about 98 random bits. */
function suggestPassword(): string {
    const letters = 'abcdefghjkmnpqrstuvwxyz23456789';
    const out: string[] = [];
    while (out.length < 20) {
        const byte = crypto.getRandomValues(new Uint8Array(1))[0]!;
        if (byte < 248) out.push(letters[byte % letters.length]!); // 248 = 8 x 31: every letter as likely
    }
    return out.join('').replace(/(.{5})(?=.)/g, '$1-');
}

async function changePassword() {
    const note = $('ssh-new-note');
    const [one, two] = [$<HTMLInputElement>('ssh-new').value, $<HTMLInputElement>('ssh-new2').value];
    if (one.length < 8) { note.textContent = 'At least 8 characters, please.'; return; }
    if (one !== two) { note.textContent = "The two don't match."; return; }
    note.textContent = '';
    if (!(await confirmBox('Change the password of this robot?\n\nWrite the new one down first. Other computers and programs that '
        + 'sign in to the robot with the old password will need the new one.', 'Change it'))) return;
    const result = await runDaemon('ssh-password');
    if (result?.passwordChanged) {
        for (const id of ['ssh-pass', 'ssh-new', 'ssh-new2']) $<HTMLInputElement>(id).value = '';
        note.textContent = 'Changed.';
    } else note.textContent = 'Not changed: see the task below.';
}

async function runDaemon(action: string): Promise<Record<string, unknown> | null> {
    if (!selected || jobRunning) return null;
    if (CONFIRM[action] && !(await confirmBox(CONFIRM[action], 'Go ahead'))) return null;
    const body: Record<string, unknown> = {
        action, sshUser: $<HTMLInputElement>('ssh-user').value, sshPassword: $<HTMLInputElement>('ssh-pass').value,
    };
    if (action === 'restore') body.backup = $<HTMLSelectElement>('backup-select').value;
    if (action === 'restore-full') body.backup = $<HTMLSelectElement>('bk-select').value;
    if (action === 'wifi-join') {
        body.ssid = $<HTMLInputElement>('wifi-ssid').value.trim();
        body.wifiPassword = $<HTMLInputElement>('wifi-pass').value;
    }
    if (action === 'ssh-password') body.newPassword = $<HTMLInputElement>('ssh-new').value;
    let jobId: string;
    try {
        jobId = (await api.daemon(selected, body)).job;
    } catch (e) {
        void alertBox(e instanceof ApiError && e.status === 409 && !/backup/i.test(errText(e))
            ? 'Another robot task is still running.' : errText(e));
        return null;
    }
    return followJob(jobId, action);
}

/** Show a robot task's progress in the job panel until it ends. Also used for a task
 *  started somewhere else (the setup wizard, or before this window was opened). */
async function followJob(jobId: string, action: string): Promise<Record<string, unknown> | null> {
    jobRunning = true;
    const done = working();
    setDaemonButtons(false);
    show($('job'), true);
    $('job').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    $('job-log').textContent = '';
    let since = 0;
    let job: Job | null = null;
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
    } catch (e) {
        $('job-log').textContent += `\nLost track of this task: ${errText(e)}\n`;
        lostTrack($('job-state'));
    } finally {
        done();
        jobRunning = false;
        setDaemonButtons(true);
        if (selected) await loadBackups(selected);
        await afterChange();
    }
    return job?.result ?? null;
}

/** Pick up a task that is running without this tab following it. */
async function watchForJobs() {
    if (jobRunning || document.hidden) return;
    let job: Job | null;
    try {
        job = (await api.currentJob()).job;
    } catch {
        return;
    }
    if (!job || jobRunning) return;
    // The Conversation app tab's own look at the robot changes nothing. Following it here ended in
    // ROBOTS_CHANGED, which made that tab look again: an endless loop that kept refreshing it.
    if (job.action === 'conversation') return;
    if (job.robot && job.robot !== selected && robots.some((r) => r.id === job!.robot)) {
        selected = job.robot;
        renderList();
        renderDetail();
    }
    await followJob(job.id, job.action ?? '');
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
        if (!backups.length) $('job-log').textContent += 'No older versions kept on the robot.\n';
    }
    const wifi = result.wifi as WifiStatus | undefined;
    if (wifi) renderWifi(wifi);
    if (action === 'wifi-join') { $<HTMLInputElement>('wifi-pass').value = ''; void refreshRobots(); }
    if (typeof result.backup === 'string') {
        $('job-log').textContent += `\nBackup ${result.backup} is saved on this computer and verified.\n`;
    }
    if (typeof result.token === 'string') {
        $('job-log').textContent += result.new
            ? '\nA new access token was made and saved in Studio (copy it from "Access token", under Advanced).\n'
            : '\nThe access token is saved in Studio.\n';
    }
}

function setDaemonButtons(enabled: boolean) {
    const ready = backupsReady();
    document.querySelectorAll<HTMLButtonElement>('[data-daemon]').forEach((b) => {
        const blocked = CHANGES.has(b.dataset.daemon!) && b.dataset.daemon !== 'restore-full' && !ready;
        b.disabled = !enabled || blocked;
        b.title = viaRelay('selected') ? HOME_ONLY : blocked ? 'Back up the robot first (Backups on this computer)' : '';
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

async function removeRobot(r: { id: string; name: string; host: string }) {
    if (!(await confirmBox(`Remove ${r.name} (${r.host}) from Studio? Nothing changes on the robot, and its backups `
        + 'on this computer are kept.', 'Remove'))) return;
    await api.removeRobot(r.id);
    if (selected === r.id) selected = null;
    await afterChange();
}

export function showRelayButton(mode: string) {
    show($('relay-robots'), mode !== 'off');
}

export function initRobots() {
    $('relay-robots').onclick = () => void relayRobots();
    $('setup-robot').onclick = () => openWizard();
    $('ssh-save').onclick = () => void changePassword();
    $('ssh-suggest').onclick = () => {
        const made = suggestPassword();
        for (const id of ['ssh-new', 'ssh-new2']) $<HTMLInputElement>(id).value = made;
        $<HTMLInputElement>('ssh-new').type = 'text'; // to write it down
        $('ssh-new-note').textContent = 'Write it down, then press "Change the password".';
    };
    $('ssh-new-copy').onclick = () => {
        const v = $<HTMLInputElement>('ssh-new').value;
        if (v) void copy(v, $('ssh-new-copy'));
    };
    $('ssh-trust').onclick = async () => {
        const r = robots.find((x) => x.id === selected);
        if (!r || !(await confirmBox(`Trust ${r.name} again?\n\nDo this after resetting, reflashing or replacing the robot. Studio forgets `
            + "its identity and its saved password, and signs in with Pollen's default password next time, unless you type another.",
            'Trust it again'))) return;
        await api.trustAgain(r.id);
        await afterChange();
    };
    $('idle-save').onclick = () => void saveIdle();
    $('idle-form').addEventListener('input', () => { idleTyped = true; $('idle-status').textContent = 'Unsaved changes'; });
    $('bk-delete').onclick = () => void deleteBackup();
    $('rd-save').onclick = async () => {
        if (!selected) return;
        try {
            await api.updateRobot(selected, {
                host: $<HTMLInputElement>('rd-host').value.trim(),
                apiPort: Number($<HTMLInputElement>('rd-api-port').value),
                signalingPort: Number($<HTMLInputElement>('rd-sig-port').value),
                connection: $<HTMLSelectElement>('rd-connection').value as 'local' | 'relay',
            });
            savedBox('rd-host', 'rd-api-port', 'rd-sig-port', 'rd-connection');
            await afterChange();
            $('rd-status').textContent = 'Saved.';
        } catch (e) { $('rd-status').textContent = errText(e); }
    };
    $('rd-rename').onclick = async () => {
        const name = $<HTMLInputElement>('rd-name').value.trim();
        const note = $('rd-name-note');
        if (!selected || !name) return;
        note.textContent = 'Renaming…';
        try {
            await api.renameRobot(selected, name);
            savedBox('rd-name');
            note.textContent = `Renamed to ${name}.`;
        } catch (e) {
            // The robot is off or its software is too old: rename it in Studio at least.
            await api.updateRobot(selected, { name }).catch(() => {});
            savedBox('rd-name');
            note.textContent = `Renamed in Studio only (${errText(e)}). Rename again when the robot is on to change its own name.`;
        }
        await afterChange();
    };
    $('rd-select').onclick = async () => {
        if (!selected) return;
        await api.selectRobot(selected);
        await afterChange();
    };
    $('rd-remove').onclick = () => {
        const r = robots.find((x) => x.id === selected);
        if (r) void removeRobot(r);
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
    const ps = $<HTMLInputElement>('wifi-ps');
    ps.onchange = async () => {
        const want = ps.checked;
        ps.checked = !want; // shows the real state until the robot confirms
        await runDaemon(want ? 'wifi-powersave-on' : 'wifi-powersave-off');
        const r = robots.find((x) => x.id === selected);
        if (r) await loadWifi(r);
    };
    $('wifi-scan').onclick = () => { const r = robots.find((x) => x.id === selected); if (r) void loadWifi(r, true); };
    $('wifi-join').onclick = () => {
        if (!$<HTMLInputElement>('wifi-ssid').value.trim()) { void alertBox('Choose a network first (Look for networks).'); return; }
        void runDaemon('wifi-join');
    };
    // A backup started in the setup wizard keeps going when the wizard is closed:
    // show it (and any other robot task) here.
    setInterval(() => void watchForJobs(), 3000);
}
