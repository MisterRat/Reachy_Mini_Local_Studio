/**
 * Setup wizard: find the robot, connect to it, back it up. Opens by itself until
 * it has been finished once; "Set up a robot" (Robots tab) and "Run the setup
 * wizard again" (Settings) open it again. Nothing on the robot changes here
 * except reading it for the backup, and its Wi-Fi when it is on its own hotspot.
 */

import { ApiError, api, type BackupList, type Found, type Hotspot, type Job, type Robot } from './api.js';
import { ROBOTS_CHANGED, emit, errText, h, showTab } from './ui.js';

type Check = { name: string; ok: boolean; detail: string; fix?: string };

const HOTSPOT_HOST = '10.42.0.1'; // the robot, on its own hotspot
const STEPS = ['Find your robot', 'Connect', 'Back up'];

let dlg: HTMLDialogElement | null = null;
let body: HTMLElement;
let stepLabel: HTMLElement;
let robot: Robot | null = null;
let hotspot: Hotspot | null = null; // as of the last search
let sshUser = 'pollen';
let sshPass = ''; // empty: the saved password, or Pollen's default

export function openWizard() {
    if (dlg) return;
    robot = null;
    dlg = h('dialog', { className: 'wizard' });
    stepLabel = h('p', { className: 'hint wz-step' });
    body = h('div', { className: 'wz-body' });
    const close = h('button', { type: 'button', className: 'secondary wz-close', title: 'Close' }, 'Close');
    close.onclick = () => closeWizard();
    dlg.append(h('div', { className: 'card' }, h('div', { className: 'row' }, stepLabel, h('span', { className: 'spacer' }), close), body));
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); closeWizard(); });
    document.body.append(dlg);
    dlg.showModal();
    void stepFind();
}

function closeWizard() {
    dlg?.close();
    dlg?.remove();
    dlg = null;
    emit(ROBOTS_CHANGED);
    // A task still running (usually the backup) carries on: show where to follow it.
    void api.currentJob().then(({ job }) => { if (job) showTab('robots'); }).catch(() => {});
}

function setStep(n: number, ...content: Array<Node | string>) {
    stepLabel.textContent = `Step ${n} of ${STEPS.length} · ${STEPS[n - 1]}`;
    body.replaceChildren(...content);
    // The step's title first, also for a screen reader; not the Close button.
    const title = body.querySelector<HTMLElement>('h2');
    if (title) { title.tabIndex = -1; title.focus(); }
}

const p = (text: string, cls = '') => h('p', { className: cls }, text);
const btn = (label: string, onclick: () => void, secondary = false) => {
    const b = h('button', { type: 'button', className: secondary ? 'secondary' : '' }, label);
    b.onclick = onclick;
    return b;
};

// ------------------------------------------------------------ 1. find

async function stepFind() {
    const status = p('Looking for Reachy Minis on your network…', 'hint');
    const list = h('div', { className: 'wz-list' });
    const manual = h('div', { className: 'stack hidden' });
    const address = h('input', { type: 'text', placeholder: 'reachy-mini.local or 192.168.1.50', autocomplete: 'off' });
    manual.append(p("Type the robot's address:", 'hint'),
        h('div', { className: 'row' }, address, btn('Use this address', () => {
            const host = address.value.trim();
            if (host) void choose({ host, name: host, api_port: 8000 });
        })));
    const own = h('div', { className: 'hidden' });
    const again = btn('Search again', () => void search(), true);
    const notListed = btn("My robot isn't listed", () => { manual.classList.remove('hidden'); address.focus(); }, true);
    setStep(1,
        h('h2', {}, 'Find your robot'),
        p('Switch Reachy Mini on and wait until it has started (about a minute). This computer and the robot need to be on the same Wi-Fi.'),
        status, list, own, h('div', { className: 'row' }, again, notListed), manual);

    async function search() {
        again.disabled = true;
        status.textContent = 'Looking for Reachy Minis on your network…';
        list.replaceChildren();
        own.className = 'hidden';
        try {
            const res = await api.discover();
            const { found } = res;
            hotspot = res.hotspot;
            status.textContent = found.length
                ? (found.length === 1 ? 'Found your robot:' : `Found ${found.length} robots. Pick yours:`)
                : hotspot.inRange ? 'No robot found on your Wi-Fi.' : 'No robot found yet. Check that it is switched on and on the same Wi-Fi, then search again. Or type its address.';
            if (!found.some((f) => f.hotspot) && (hotspot.inRange || !found.length)) {
                own.replaceChildren(...hotspotHelp(hotspot));
                own.className = 'wz-own';
                void watchForHotspot(own, () => void search());
            }
            for (const f of found) {
                const card = h('button', { type: 'button', className: 'secondary wz-card' },
                    h('strong', {}, f.name), h('span', { className: 'hint' }, (f.hotspot ? 'on its own hotspot' : f.host) + (f.version ? ` · software ${f.version}` : '')));
                card.onclick = () => void choose(f);
                list.append(card);
            }
        } catch (e) {
            status.textContent = `The search failed: ${errText(e)}`;
        } finally {
            again.disabled = false;
        }
    }
    await search();
}

/** How to reach a robot that has no Wi-Fi: over the hotspot it turns on by itself. */
function hotspotHelp(own: Hotspot): Node[] {
    return [
        h('strong', {}, own.inRange ? 'A Reachy Mini in range has its own hotspot on' : 'Is Reachy not on your Wi-Fi?'),
        p(own.inRange ? "It isn't on your Wi-Fi: it is new, or it lost its network. You can put it on your Wi-Fi from here."
            : 'A robot without Wi-Fi turns on its own hotspot, when it starts or after a few minutes. You can put it on your Wi-Fi from there.'),
        h('p', {}, 'Connect this computer to the Wi-Fi network ', h('code', {}, own.ssid), ' with the password ',
            h('code', {}, own.password), '. Studio carries on by itself once you are on it.'),
        p("This computer has no internet while it's on the hotspot.", 'hint'),
    ];
}

/** While the hotspot's help is on screen: notice that this computer has joined it. */
async function watchForHotspot(shown: HTMLElement, joined: () => void) {
    const text = shown.firstChild;
    for (;;) {
        await new Promise((r) => setTimeout(r, 3000));
        if (!shown.isConnected || shown.className === 'hidden' || shown.firstChild !== text) return;
        const { found } = await api.discover(true).catch(() => ({ found: [] }));
        if (found.length && shown.isConnected && shown.firstChild === text) { joined(); return; }
    }
}

async function choose(f: Pick<Found, 'host' | 'name' | 'api_port'> & Partial<Found>) {
    try {
        const { robots } = await api.robots();
        const known = robots.find((r) => (f.hotspot ? r.id === f.knownId : r.host === f.host && r.connection !== 'relay'));
        robot = known && known.host !== f.host ? await api.updateRobot(known.id, { host: f.host }) : known
            ?? await api.addRobot({ name: f.name, host: f.host, apiPort: f.api_port });
        await api.selectRobot(robot.id);
        void stepConnect();
    } catch (e) {
        body.append(p(`Could not add it: ${errText(e)}`, 'error'));
    }
}

// ------------------------------------------------------------ 2. connect

async function stepConnect() {
    const r = robot!;
    const list = h('ul', { className: 'wz-checks' });
    const next = h('div', { className: 'row' });
    setStep(2, h('h2', {}, `Connect to ${r.name}`), list, next);
    const line = (text: string) => {
        const li = h('li', { className: 'busy' }, text);
        list.append(li);
        return {
            ok: (t?: string) => { li.className = 'ok'; if (t) li.textContent = t; },
            fail: (t: string) => { li.className = 'fail'; li.textContent = t; },
        };
    };

    const reach = line('Reaching the robot…');
    let st = await api.robotStatus(r.id).catch(() => ({ reachable: false } as { reachable: boolean; authorized?: boolean }));
    if (!st.reachable) {
        reach.fail(`Can't reach ${r.host}. Is it switched on, and on the same Wi-Fi as this computer?`);
        next.append(btn('Try again', () => void stepConnect()), btn('Back', () => void stepFind(), true));
        return;
    }
    reach.ok(`The robot answers at ${r.host}.`);

    const info: BackupList = await api.backups(r.id);
    if (!info.required) {
        // Simulator or Lite: nothing to sign in to or back up.
        line('').ok(st.authorized === false
            ? 'Connected, but it asks for an access token: paste it in Settings, Robots, Advanced.'
            : 'Connected. This is the simulator or a Reachy Mini Lite: it has nothing to back up.');
        next.append(btn('Finish', () => void finish('control')));
        return;
    }

    const sign = line(`Signing in to the robot as ${sshUser}…`);
    const job = await runJob(r.id, { action: 'status', autoBackup: false }, () => {});
    if (job.state !== 'done') {
        if (/not the one Studio saw before/.test(job.error ?? '')) {
            sign.fail(firstLine(job.error));
            next.append(btn('It was reset or replaced: trust it again', () => {
                void api.trustAgain(r.id).then(() => stepConnect());
            }), btn('Back', () => void stepFind(), true));
            return;
        }
        const refused = /refused|password/i.test(job.error ?? '');
        sign.fail(refused
            ? `The robot didn't accept the password for "${sshUser}". If it was changed (maybe on another computer), type it here:`
            : `Signing in failed: ${firstLine(job.error)}`);
        next.append(credentials(() => void stepConnect()), btn('Back', () => void stepFind(), true));
        return;
    }
    sign.ok(`Signed in. The robot runs ${String(job.result?.installed ?? 'its software')}.`);
    st = await api.robotStatus(r.id);
    if (st.authorized === false) line('').fail('The robot asks for an access token Studio does not have. Paste it in Settings, Robots, Advanced.');
    else line('').ok('Studio can control the robot.');
    if (info.verified && await onHotspot()) next.append(btn('Next: put it on your Wi-Fi', () => void stepWifi()));
    else next.append(btn('Next: back it up', () => void stepBackup()));
}

// ------------------------------------------------------------ on its hotspot: to your Wi-Fi

async function onHotspot(): Promise<boolean> {
    const { robots } = await api.robots();
    return robots.find((x) => x.id === robot!.id)?.host === HOTSPOT_HOST;
}

async function stepWifi() {
    const r = robot!;
    const names = h('datalist', { id: 'wz-networks' });
    const ssid = h('input', { type: 'text', autocomplete: 'off' });
    ssid.setAttribute('list', 'wz-networks');
    const pass = h('input', { type: 'password', autocomplete: 'new-password' });
    const note = p('', 'hint');
    const area = h('div', { className: 'stack' });
    const move = btn('Move it to this network', () => void run());
    setStep(2,
        h('h2', {}, `Put ${r.name} on your Wi-Fi`),
        p('Type the name and password of your Wi-Fi network. They go straight to the robot; Studio doesn\'t keep the password.'),
        h('div', { className: 'grid2' }, h('label', { className: 'stack' }, 'Network', ssid),
            h('label', { className: 'stack' }, 'Password', pass)),
        names, h('div', { className: 'row' }, move, btn('Later', () => void finish('control'), true)), note, area);
    // What the robot sees; while it is a hotspot itself, often nothing.
    void api.robotWifi(r.id, { sshUser, sshPassword: sshPass }).then((now) => {
        for (const n of new Set((now.networks ?? []).map((x) => x.ssid))) names.append(new Option(n, n));
    }).catch(() => {});

    async function run() {
        const name = ssid.value.trim();
        if (!name) { ssid.focus(); return; }
        move.disabled = true;
        area.replaceChildren();
        note.textContent = 'Asking the robot to change networks…';
        const job = await runJob(r.id, { action: 'wifi-join', ssid: name, wifiPassword: pass.value }, (l) => {
            if (/hotspot goes off/.test(l)) {
                note.textContent = '';
                area.replaceChildren(h('div', { className: 'wz-own' }, h('strong', {}, `Now put this computer back on ${name}`),
                    p(`Studio looks for ${r.name} there and carries on by itself. If ${hotspot?.ssid ?? 'the hotspot'} comes back `
                        + "after a minute, the password was wrong or the network is out of the robot's reach: join it again."),
                    p('Waiting for the robot…', 'hint')));
            }
        });
        area.replaceChildren();
        note.textContent = '';
        move.disabled = false;
        if (job.state !== 'done') { area.append(p(firstLine(job.error), 'error')); return; }
        pass.value = '';
        setStep(2, h('h2', {}, `${r.name} is on your Wi-Fi`),
            p(`It is on ${name} now. If it ever loses it, its hotspot comes back, so you can do this again.`),
            ...(await nextStep()));
    }
}

function credentials(retry: () => void): HTMLElement {
    const user = h('input', { type: 'text', value: sshUser, size: 10 });
    const pass = h('input', { type: 'password', value: '', size: 14, placeholder: 'password' });
    return h('div', { className: 'row' },
        h('label', {}, 'User ', user), h('label', {}, 'Password ', pass),
        btn('Try again', () => { sshUser = user.value.trim() || 'pollen'; sshPass = pass.value || sshPass; retry(); }));
}

// ------------------------------------------------------------ 3. back up

async function stepBackup() {
    const r = robot!;
    const info = await api.backups(r.id);
    const folder = h('input', { type: 'text', value: info.root, className: 'wz-folder' });
    const pick = btn('Choose…', async () => {
        const res = await api.pickFolder(folder.value);
        if (!res.supported) { pick.classList.add('hidden'); folder.focus(); return; }
        if (res.path) folder.value = res.path;
    }, true);
    const area = h('div', { className: 'stack' });
    const start = btn(info.verified ? 'Make a new backup' : 'Start the backup', () => void run());
    const existing = info.backups.find((b) => b.verified);
    setStep(3,
        h('h2', {}, `Back up ${r.name}`),
        p('Before Studio changes anything on your robot, it saves a complete copy on this computer, so you can always put the robot back exactly as it was.'),
        h('ul', {},
            h('li', {}, 'its software (the robot program and its apps)'),
            h('li', {}, 'its settings, files and the voice app\'s memory'),
            h('li', {}, 'its Wi-Fi networks and system settings')),
        h('label', { className: 'stack' }, 'Save backups in', h('div', { className: 'row' }, folder, pick)),
        p('For example a backup drive or a folder on your NAS. Backups already made stay where they are.', 'hint'),
        existing ? p(`This robot already has a verified backup from ${fmtDate(existing.created)}.`, 'hint') : '',
        h('div', { className: 'row' }, start, ...(existing ? [btn('Finish', () => void finish('control'), true)] : [])),
        area);

    async function run() {
        start.disabled = true;
        area.replaceChildren();
        const chosen = folder.value.trim();
        if (chosen !== info.root) {
            try { await api.saveSettings({ backup_folder: chosen }); } catch (e) {
                area.append(p(`Could not use that folder: ${errText(e)}`, 'error'));
                start.disabled = false;
                return;
            }
        }
        area.append(p('Checking everything is ready…', 'hint'));
        const check = await runJob(r.id, { action: 'backup-check' }, () => {});
        area.replaceChildren();
        const checks = (check.result?.checks as Check[] | undefined) ?? [];
        const ul = h('ul', { className: 'wz-checks' });
        for (const c of checks) ul.append(h('li', { className: c.ok ? 'ok' : 'fail' }, c.detail ? `${c.name}: ${c.detail}` : c.name));
        area.append(ul);
        if (check.state !== 'done' || !check.result?.ok) {
            if (check.error) area.append(p(firstLine(check.error), 'error'));
            if (checks.some((c) => c.fix === 'wifi-powersave-off')) {
                const fix = btn('Turn Wi-Fi power saving off', async () => {
                    fix.disabled = true;
                    start.disabled = true;
                    const note = p('Turning it off; the robot reconnects to its Wi-Fi (a few seconds)…', 'hint');
                    area.append(note);
                    const job = await runJob(r.id, { action: 'wifi-powersave-off' }, () => {});
                    if (job.state === 'done') { void run(); return; }
                    note.textContent = `Could not turn it off: ${firstLine(job.error)}`;
                    note.className = 'error';
                    fix.disabled = false;
                    start.disabled = false;
                });
                area.append(h('div', { className: 'row' }, fix));
            }
            area.append(p('Fix what is marked, then press Start again.', 'hint'));
            start.disabled = false;
            return;
        }
        const stages = ['Packing on the robot', 'Copying to this computer', 'Checking every file'];
        const bar = h('div', { className: 'wz-stages' }, ...stages.map((s) => h('span', {}, s)));
        const now = p('Starting…', 'hint');
        const log = h('pre', { className: 'job' });
        area.append(bar, now, h('details', {}, h('summary', {}, 'Details'), log),
            p('You can close this window: the backup keeps going, and Settings, Robots shows its progress.', 'hint'));
        const mark = (i: number) => bar.querySelectorAll('span').forEach((s, k) => {
            s.className = k < i ? 'done' : k === i ? 'busy' : '';
        });
        mark(0);
        const job = await runJob(r.id, { action: 'backup' }, (lineText) => {
            log.textContent += lineText + '\n';
            if (/Packing/.test(lineText)) mark(0);
            if (/Copying/.test(lineText)) mark(1);
            if (/Reading it back|matches the robot/.test(lineText)) mark(2);
            const mb = /(\d+) of (\d+) MB/.exec(lineText);
            now.textContent = mb ? `${mb[1]} of ${mb[2]} MB copied` : lineText.replace(/^\d\d:\d\d:\d\d\s+/, '');
        });
        if (job.state !== 'done') {
            now.textContent = '';
            area.append(p(`The backup did not finish: ${firstLine(job.error)}`, 'error'),
                p('Nothing on the robot was changed. Press Start to try again.', 'hint'));
            start.disabled = false;
            return;
        }
        mark(3);
        void stepDone(String(job.result?.backup ?? ''));
    }
}

async function stepDone(name: string) {
    const info = await api.backups(robot!.id);
    const b = info.backups.find((x) => x.name === name) ?? info.backups[0];
    setStep(3,
        h('h2', {}, 'Your robot is backed up'),
        h('ul', { className: 'wz-checks' },
            h('li', { className: 'ok' }, `Backup verified: ${b?.files?.toLocaleString() ?? '?'} items, ${b?.bytes ? (b.bytes / 1e6).toFixed(0) : '?'} MB`),
            h('li', { className: 'ok' }, `Saved in ${b?.folder ?? info.folder}`)),
        p('Studio can now make changes to the robot. It makes a fresh backup before every software change, and never deletes backups by itself.'),
        ...(await onHotspot() ? [h('div', { className: 'row' }, btn('Next: put it on your Wi-Fi', () => void stepWifi()))]
            : await nextStep()));
}

/** What is still needed before Reachy can chat. */
async function nextStep(): Promise<HTMLElement[]> {
    const ready = await api.config().then((c) => c.llm.enabled, () => false);
    return ready ? [h('div', { className: 'row' }, btn('Talk to Reachy', () => void finish('control')))]
        : [p('One more thing before you can chat: Reachy needs an AI model to think with. Any server that works like OpenAI\'s will do, '
            + 'such as Ollama, LM Studio or Open WebUI on your own computer.'),
        h('div', { className: 'row' }, btn('Set up my AI', () => void finish('settings#set-ai')), btn('Later', () => void finish('control'), true))];
}

async function finish(next: string) {
    try { await api.saveSettings({ setup_done: true }); } catch { /* the wizard opens again next time */ }
    closeWizard();
    showTab(next);
}

// ------------------------------------------------------------ helpers

async function runJob(robotId: string, extra: Record<string, unknown>, onLine: (l: string) => void): Promise<Job> {
    let id: string;
    try {
        id = (await api.daemon(robotId, { sshUser, sshPassword: sshPass, ...extra })).job;
    } catch (e) {
        const msg = e instanceof ApiError && e.status === 409 && !/backup/i.test(errText(e))
            ? 'Another robot task is still running; wait for it and try again.' : errText(e);
        return { id: '', title: '', state: 'failed', lines: [], next: 0, result: null, error: msg };
    }
    let since = 0;
    for (;;) {
        const job = await api.job(id, since);
        since = job.next;
        job.lines.forEach(onLine);
        if (job.state !== 'running') return job;
        await new Promise((r) => setTimeout(r, 700));
    }
}

function firstLine(text: string | null | undefined): string {
    return (text ?? "unknown error").split("\n")[0] ?? "";
}

function fmtDate(iso: string | null): string {
    return iso ? iso.replace('T', ' ').slice(0, 16) : 'an earlier date';
}
