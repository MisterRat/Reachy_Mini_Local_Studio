/** Settings tab: AI model, voice, MCP server, remote access, app behaviour. */

import { api, type AppInfo, type Job, type Pictures, type Settings } from './api.js';
import { showRelayButton } from './robots.js';
import { $, SETTINGS_CHANGED, confirmBox, copy, emit, errText, h, lostTrack, show } from './ui.js';

let current: Settings | null = null;
let app: AppInfo | null = null;
const SECRET_INPUTS: Record<string, string> = {
    'mcp-token': 'mcp_token', 'ui-token': 'ui_token', 'relay-key': 'relay_key', 'relay-mcp-token': 'relay_mcp_token',
};

type Field = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;
/** What was changed on the page and isn't saved yet: never overwritten by what Studio has. */
const touched = new Set<Field>();
const valueOf = (el: Field) => (el instanceof HTMLInputElement && el.type === 'checkbox' ? String(el.checked) : el.value);

function showUnsaved() {
    document.querySelector('[data-tab=settings]')?.classList.toggle('unsaved', touched.size > 0);
    const el = $('settings-status');
    if (touched.size) status('Unsaved changes');
    else if (el.textContent === 'Unsaved changes') status('');
}

/** Save the page. What is typed while it saves stays, as unsaved. */
async function savePage(): Promise<void> {
    const sent = new Map([...touched].map((el) => [el, valueOf(el)]));
    const saved = await api.saveSettings(collect());
    for (const [el, value] of sent) if (valueOf(el) === value) touched.delete(el);
    fill(saved);
}

const fieldsOf = () => document.querySelectorAll<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>('[data-setting]');

// ------------------------------------------------------------ AI model list

let modelsAsked = 0;

/** Make sure the model dropdown has *name* (the saved model, even if the server no longer lists it). */
function keepModelOption(name: string) {
    const select = $<HTMLSelectElement>('llm-model');
    if (![...select.options].some((o) => o.value === name)) {
        select.add(new Option(name || 'Not set: pick a model', name));
    }
}

/** Fill the model dropdown from the server URL and key on the page (saved or just typed). */
async function loadModelList() {
    const ask = ++modelsAsked;
    const select = $<HTMLSelectElement>('llm-model');
    const note = $('llm-models-note');
    const keep = select.value || String(current?.llm_model ?? '');
    const url = (document.querySelector<HTMLInputElement>('[data-setting="llm_base_url"]')?.value ?? '').trim();
    const key = (document.querySelector<HTMLInputElement>('[data-secret="llm_api_key"]')?.value ?? '').trim();
    note.className = 'hint';
    note.textContent = 'Asking the server for its models…';
    let res: { models: string[]; error: string | null };
    try {
        res = await api.modelsLookup(url, key);
    } catch (e) {
        res = { models: [], error: errText(e) };
    }
    if (ask !== modelsAsked) return; // a newer request is on its way
    select.replaceChildren();
    if (!keep) select.add(new Option('Not set: pick a model', ''));
    for (const name of res.models) select.add(new Option(name, name));
    keepModelOption(keep);
    select.value = keep;
    if (res.error) {
        note.className = 'hint error';
        note.textContent = `${res.error} The model stays as it is.`;
    } else {
        const missing = keep && !res.models.includes(keep);
        note.textContent = `${res.models.length} model${res.models.length === 1 ? '' : 's'} on the server.`
            + (missing ? ` The saved model (${keep}) isn't one of them.` : '');
        if (missing) note.className = 'hint error';
    }
}

function fill(s: Settings) {
    current = s;
    keepModelOption(String(s.llm_model ?? ''));
    for (const el of fieldsOf()) {
        if (touched.has(el)) continue;
        const v = s[el.dataset.setting!];
        if (el instanceof HTMLInputElement && el.type === 'checkbox') el.checked = !!v;
        else el.value = v == null ? '' : String(v);
    }
    for (const el of document.querySelectorAll<HTMLInputElement>('[data-secret]')) {
        if (!touched.has(el)) el.value = '';
        el.placeholder = s.secretsSet[el.dataset.secret!] ? 'saved — type to replace' : 'none';
    }
    for (const [id, key] of Object.entries(SECRET_INPUTS)) {
        const el = $<HTMLInputElement>(id);
        el.type = 'password';
        el.dataset.loaded = '';
        el.value = s.secretsSet[key] ? '••••••••••••••••' : '';
    }
    $('llm-test').onclick = () => void testAi('llm');
    $('llm-models-refresh').onclick = () => void loadModelList();
    document.querySelector<HTMLInputElement>('[data-setting="llm_base_url"]')!.onchange = () => void loadModelList();
    document.querySelector<HTMLInputElement>('[data-secret="llm_api_key"]')!.onchange = () => void loadModelList();
    void loadModelList();
    $('voice-test').onclick = () => void testAi('voice');

    document.querySelectorAll<HTMLButtonElement>('[data-secret-show]').forEach((b) => { b.textContent = 'Show'; });
    showRemoteMode();
    showRelayButton(String(s.remote_mode ?? 'off'));
    if (s.system_prompt) $<HTMLDetailsElement>('own-prompt').open = true;
    status('');
    showUnsaved();
}

function showRemoteMode() {
    const mode = $<HTMLSelectElement>('remote-mode').value;
    show($('remote-cloudflare'), mode === 'cloudflare');
    show($('remote-hf'), mode === 'huggingface');
    const url = (current?.relay_url as string | undefined)?.replace(/\/+$/, '');
    $('relay-mcp-url').textContent = url ? `${url}/mcp` : '<relay address>/mcp';
}

async function pollJob(id: string, logEl: HTMLElement, stateEl: HTMLElement): Promise<Job> {
    let since = 0;
    for (;;) {
        const job = await api.job(id, since);
        since = job.next;
        if (job.lines.length) {
            logEl.textContent += job.lines.join('\n') + '\n';
            logEl.scrollTop = logEl.scrollHeight;
        }
        stateEl.textContent = job.state === 'running' ? 'working…' : job.state === 'done' ? 'done' : 'failed';
        stateEl.className = `pill ${job.state === 'running' ? 'busy' : job.state === 'done' ? 'ok' : 'err'}`;
        if (job.state !== 'running') {
            if (job.error) logEl.textContent += `\nError: ${job.error}\n`;
            return job;
        }
        await new Promise((r) => setTimeout(r, 700));
    }
}

function collect(): Record<string, unknown> {
    const out: Record<string, unknown> = {};
    for (const el of fieldsOf()) {
        const key = el.dataset.setting!;
        if (el instanceof HTMLInputElement && el.type === 'checkbox') out[key] = el.checked;
        else if (el instanceof HTMLInputElement && el.type === 'number') out[key] = Number(el.value);
        else out[key] = el.value.trim();
    }
    const secrets: Record<string, string> = {};
    for (const el of document.querySelectorAll<HTMLInputElement>('[data-secret]')) {
        if (el.value) secrets[el.dataset.secret!] = el.value.trim();
    }
    if (Object.keys(secrets).length) out.secrets = secrets;
    return out;
}

function status(text: string, err = false) {
    const el = $('settings-status');
    el.textContent = text;
    el.classList.toggle('error', err);
}

async function secretValue(id: string): Promise<string> {
    const el = $<HTMLInputElement>(id);
    if (!el.dataset.loaded) {
        el.value = (await api.secret(SECRET_INPUTS[id]!)).value ?? '';
        el.dataset.loaded = '1';
    }
    return el.value;
}

// ------------------------------------------------------------ info lines

async function refreshInfo() {
    try {
        app = await api.app();
    } catch { return; }
    const s = current;
    const ips = app.lanAddresses.length ? app.lanAddresses : ['<this computer>'];

    const mcp = $('mcp-info');
    mcp.innerHTML = '';
    if (s?.mcp_enabled) {
        const m = app.mcp;
        if (m.running) {
            const scheme = m.scheme ?? 'http';
            mcp.append('Running. AI apps on your network connect to ',
                ...ips.flatMap((ip, i) => [i ? ' or ' : '', h('code', {}, `${scheme}://${ip}:${m.port}${m.path ?? '/mcp'}`)]),
                ' (transport: Streamable HTTP).');
        } else {
            mcp.append(h('span', { className: 'error' }, `Not running: ${m.error ?? 'starting…'}`));
        }
    } else {
        mcp.textContent = 'Off.';
    }

    const oauth = $('oauth-info');
    oauth.innerHTML = '';
    try {
        const o = await api.oauth();
        if (o.enabled && o.problem) oauth.append(h('span', { className: 'error' }, o.problem));
        else if (o.enabled && o.url) oauth.append('OAuth is on. Give AI apps this address: ', h('code', {}, o.url));
        if (o.clients.length) oauth.append(h('br'), `Signed in: ${o.clients.map((c) => c.name).join(', ')}`);
    } catch { /* ignore */ }

    const remote = $('remote-info');
    remote.innerHTML = '';
    if (s?.ui_remote_access) {
        remote.append('Open ', ...ips.flatMap((ip, i) => [i ? ' or ' : '', h('code', {}, `http://${ip}:${s.ui_port}/`)]),
            ' on the other device and sign in with this token:');
    } else {
        remote.textContent = 'Only this computer can open Studio.';
    }

    $('app-info').textContent = `Version ${app.version} · ${app.platform} · secrets kept in ${app.secretStore} · settings in ${app.settingsFolder}`;
    showUpdate(app.update);
}

function showUpdate(u: AppInfo['update']) {
    const pill = $('update-pill');
    const info = $('update-info');
    info.textContent = '';
    if (!u) { show(pill, false); return; }
    if (u.ok === false) { info.textContent = u.error ?? 'Could not check.'; return; }
    if (u.available && u.latest) {
        info.innerHTML = '';
        info.append(`Version ${u.latest} is available. `,
            u.url ? h('a', { href: u.url, target: '_blank', rel: 'noopener' }, 'Download page') : '');
        pill.textContent = `Update ${u.latest}`;
        pill.title = 'A new version is available. Update it in Quick settings, This robot.';
        show(pill, true);
    } else {
        info.textContent = u.note ? `You have the latest version (${u.note}).` : 'You have the latest version.';
        show(pill, false);
    }
}

// ------------------------------------------------------------ pictures for AI apps

let picturesAsked = 0;

function showPictures(p: Pictures) {
    $<HTMLInputElement>('mcp-pictures').checked = p.allowed;
    const to = p.allowed ? 'on' : 'off';
    const why: Partial<Record<Pictures['robots'][number]['result'], string>> = {
        differs: `not switched ${to} yet: connect to it on the Reachy tab.`,
        unreachable: `can't be reached now. Studio makes sure it's ${to} the next time you connect to it on the Reachy tab.`,
        needs_backup: `not switched ${to}: Studio changes nothing on a robot until it has a backup (Settings, Robots, Back up now).`,
        failed: `couldn't be switched ${to}. Try again.`,
        // Too old to take pictures at all: only worth saying when they're wanted.
        ...(p.allowed ? { needs_update: 'needs a robot software update before it can take pictures (Settings, Robots, Advanced).' } : {}),
    };
    $('mcp-pictures-note').replaceChildren(...p.robots.flatMap((r) =>
        (why[r.result] ? [h('div', { className: 'error' }, `${r.name}: ${why[r.result]}`)] : [])));
}

async function refreshPictures() {
    const mine = ++picturesAsked;
    try {
        const p = await api.pictures();
        if (mine === picturesAsked) showPictures(p); // not over a newer click
    } catch { /* Studio is closing */ }
}

async function setPictures() {
    const el = $<HTMLInputElement>('mcp-pictures');
    const mine = ++picturesAsked;
    const allowed = el.checked;
    el.disabled = true;
    $('mcp-pictures-note').textContent = 'Telling your robots…';
    try {
        const p = await api.allowPictures(allowed);
        if (mine === picturesAsked) showPictures(p);
    } catch (err) {
        el.checked = !allowed;
        $('mcp-pictures-note').replaceChildren(h('span', { className: 'error' }, `Could not change it: ${errText(err)}`));
    } finally {
        el.disabled = false;
    }
}

// ------------------------------------------------------------ wiring

export async function loadSettings() {
    fill(await api.settings());
    void refreshPictures();
    await refreshInfo();
}

export function initSettings() {
    for (const what of ['input', 'change']) {
        $('settings-form').addEventListener(what, (e) => {
            const el = e.target as Field;
            if (!el.dataset?.setting && !el.dataset?.secret) return;
            touched.add(el);
            showUnsaved();
        });
    }
    $('settings-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        const before = current;
        $<HTMLButtonElement>('settings-save').disabled = true;
        status('Saving…');
        try {
            await savePage();
            status(touched.size ? 'Saved. What you changed since is not saved yet.' : 'Saved.');
            emit(SETTINGS_CHANGED);
            // The MCP server / remote access restart in the background.
            setTimeout(() => void refreshInfo(), 800);
            if (before && (before.ui_port !== current!.ui_port || before.ui_remote_access !== current!.ui_remote_access)
                && location.hostname !== '127.0.0.1' && location.hostname !== 'localhost') {
                status('Saved. Studio\'s address changed: reopen it at the new address.');
            }
        } catch (err) {
            status(`Could not save: ${errText(err)}`, true);
        } finally {
            $<HTMLButtonElement>('settings-save').disabled = false;
        }
    });

    document.querySelectorAll<HTMLButtonElement>('[data-secret-show]').forEach((b) => {
        b.onclick = async () => {
            const el = $<HTMLInputElement>(b.dataset.secretShow!);
            if (el.type === 'password') {
                await secretValue(el.id);
                el.type = 'text';
                b.textContent = 'Hide';
            } else {
                el.type = 'password';
                b.textContent = 'Show';
            }
        };
    });
    document.querySelectorAll<HTMLButtonElement>('[data-secret-copy]').forEach((b) => {
        b.onclick = async () => {
            const v = await secretValue(b.dataset.secretCopy!);
            if (v) await copy(v, b);
        };
    });
    document.querySelectorAll<HTMLButtonElement>('[data-secret-new]').forEach((b) => {
        b.onclick = async () => {
            const key = b.dataset.secretNew!;
            const what = key === 'mcp_token'
                ? 'Make a new MCP access token?\n\nAI apps using the old one stop working until you give them the new one, and apps signed in with OAuth are signed out.'
                : 'Make a new Studio access token?\n\nOther devices will have to sign in again with the new one.';
            if (!(await confirmBox(what, 'Make a new token'))) return;
            const { value } = await api.newSecret(key);
            const id = Object.entries(SECRET_INPUTS).find(([, k]) => k === key)![0];
            const el = $<HTMLInputElement>(id);
            el.value = value;
            el.dataset.loaded = '1';
            el.type = 'text';
            document.querySelector<HTMLButtonElement>(`[data-secret-show="${id}"]`)!.textContent = 'Hide';
            if (current) current.secretsSet[key] = true;
            void refreshInfo();
        };
    });
    $('mcp-pictures').onchange = () => void setPictures();
    $('oauth-signout').onclick = async () => {
        if (!(await confirmBox('Sign out every AI app that connected with OAuth? They can sign in again with the MCP token.', 'Sign out all'))) return;
        await api.oauthSignOut();
        void refreshInfo();
    };
    $('remote-mode').addEventListener('change', showRemoteMode);
    $('relay-check').onclick = async () => {
        const out = $('relay-check-result');
        out.textContent = 'Checking…';
        try {
            const r = await api.remoteCheck();
            out.textContent = `Relay OK (v${r.version}${r.turn ? ', video relay on' : ', no TURN key'}${r.mcp ? ', MCP on' : ''}).`;
        } catch (e) { out.textContent = errText(e); }
    };
    $('cf-deploy').onclick = async () => {
        const token = $<HTMLInputElement>('cf-token').value.trim();
        if (!token) { $<HTMLInputElement>('cf-token').focus(); return; }
        const btn = $<HTMLButtonElement>('cf-deploy');
        btn.disabled = true;
        show($('cf-job'), true);
        $('cf-job-log').textContent = '';
        try {
            const { job } = await api.cloudflareSetup({ apiToken: token, accountId: $<HTMLInputElement>('cf-account').value.trim(),
                                                        shareTts: $<HTMLInputElement>('cf-share-tts').checked });
            const done = await pollJob(job, $('cf-job-log'), $('cf-job-state'));
            if (done.state === 'done') {
                $<HTMLInputElement>('cf-token').value = '';
                await loadSettings();
                emit(SETTINGS_CHANGED);
            }
        } catch (e) {
            $('cf-job-log').textContent += errText(e);
            lostTrack($('cf-job-state'));
        } finally {
            btn.disabled = false;
        }
    };
    $('check-update').onclick = async () => {
        $('update-info').textContent = 'Checking…';
        try { showUpdate(await api.checkUpdate()); } catch (e) { $('update-info').textContent = errText(e); }
    };
    window.addEventListener('studio:tab', (e) => {
        if ((e as CustomEvent).detail === 'settings') void loadSettings();
    });
}

export const appInfo = () => app;

/** Settings → Test AI model / Test voice: save, then try that part once. */
async function testAi(part: 'llm' | 'voice') {
    const btn = $<HTMLButtonElement>(`${part}-test`);
    const note = $(`${part}-test-status`);
    const list = $(`${part}-test-results`);
    const audio = part === 'voice' ? $<HTMLAudioElement>('voice-test-audio') : null;
    btn.disabled = true;
    list.innerHTML = '';
    show(list, false);
    if (audio) show(audio, false);
    note.className = 'hint';
    try {
        note.textContent = 'Saving…';
        await savePage();
        emit(SETTINGS_CHANGED);
        note.textContent = 'Testing (a model may take a while to load)…';
        const res = await api.testAi(part);
        for (const c of res.checks) {
            const mark = c.ok === true ? '✓' : c.ok === false ? '✗' : '–';
            list.append(h('li', { className: c.ok === true ? 'ok' : c.ok === false ? 'err' : 'skip' },
                h('strong', {}, `${mark} ${c.name}: `), c.detail));
        }
        show(list, true);
        if (res.audio && audio) {
            audio.src = `data:${res.audioType || 'audio/mpeg'};base64,${res.audio}`;
            show(audio, true);
            void audio.play().catch(() => { /* autoplay blocked: the controls are there */ });
        }
        const failed = res.checks.filter((c) => c.ok === false).length;
        note.textContent = failed ? `${failed} problem${failed > 1 ? 's' : ''} found.` : 'All working.';
        note.className = failed ? 'error' : 'hint';
    } catch (e) {
        note.textContent = `Test failed: ${errText(e)}`;
        note.className = 'error';
    } finally {
        btn.disabled = false;
    }
}
