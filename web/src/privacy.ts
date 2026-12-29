// Privacy & logs: what Studio and the robot keep, the logs (24 hours), and deleting.

import { api, type KeptItem, type StudioConfig } from './api.js';
import { HOME_ONLY, lanReason, viaRelay } from './lan.js';
import { $, ROBOTS_CHANGED, alertBox, confirmBox, errText, h } from './ui.js';

let cfg: StudioConfig | null = null;

function ssh() {
    const user = document.getElementById('ssh-user') as HTMLInputElement | null;
    const pass = document.getElementById('ssh-pass') as HTMLInputElement | null;
    return { sshUser: user?.value || 'pollen', sshPassword: pass?.value || '' };
}

function size(bytes: number): string {
    if (bytes < 1e3) return `${bytes} B`;
    if (bytes < 1e6) return `${(bytes / 1e3).toFixed(0)} KB`;
    if (bytes < 1e9) return `${(bytes / 1e6).toFixed(1)} MB`;
    return `${(bytes / 1e9).toFixed(2)} GB`;
}

function row(item: KeptItem, onDelete: () => Promise<void>, extra?: HTMLElement) {
    const title = item.name + (item.count !== undefined ? ` (${item.count} ${item.count === 1 ? 'person' : 'people'})` : '');
    const del = item.deletable ? h('button', {
        type: 'button', className: 'secondary small danger', textContent: 'Delete',
        onclick: async () => {
            if (!(await confirmBox(`Delete ${item.name}? This can't be undone.`, 'Delete'))) return;
            try { await onDelete(); } catch (e) { void alertBox(`Couldn't delete it: ${errText(e)}`); }
        },
    }) : null;
    return h('div', { className: `item kept${item.personal ? ' personal' : ''}` },
        h('div', {},
            h('strong', { textContent: title }),
            h('span', { className: 'hint', textContent: ` ${size(item.bytes)} · kept: ${item.kept}${item.personal ? ' · personal' : ''}` }),
            h('p', { className: 'hint', textContent: item.what })),
        h('div', { className: 'spacer' }), ...(extra ? [extra] : []), ...(del ? [del] : []));
}

async function loadLocal() {
    const box = $('pv-local');
    try {
        const { items } = await api.privacyLocal();
        box.replaceChildren(...items.map((it) => row(it, async () => { await api.privacyDelete(it.id); await loadLocal(); })));
    } catch (e) {
        box.replaceChildren(h('p', { className: 'hint', textContent: `Couldn't read it: ${errText(e)}` }));
    }
}

async function loadRobot(body: Record<string, unknown> = { action: 'inventory' }) {
    const box = $('pv-robot');
    const id = cfg?.robot?.id;
    if (!id) { box.replaceChildren(h('p', { className: 'hint', textContent: 'No robot yet.' })); return; }
    if (viaRelay()) { $('pv-robot-log').textContent = ''; box.replaceChildren(); return; }
    box.replaceChildren(h('p', { className: 'hint', textContent: 'Asking the robot…' }));
    try {
        const r = await api.privacyRobot(id, { ...ssh(), ...body });
        const lim = r.log.limited
            ? `The robot's log is kept 24 hours (${r.log.size} now).`
            : `The robot's log is not limited to 24 hours yet: it holds ${r.log.size}, back to ${r.log.oldest || 'when it started'}.`;
        const limitBtn = r.log.limited ? null : h('button', { type: 'button', className: 'small', textContent: 'Keep 24 hours only',
            onclick: () => void loadRobot({ action: 'limit-log' }) });
        $('pv-robot-log').replaceChildren(document.createTextNode(lim + ' '), ...(limitBtn ? [limitBtn] : []));
        box.replaceChildren(...r.items.map((it) => row(it, () => loadRobot({ action: 'delete', id: it.id }),
            it.id === 'people' ? h('button', { type: 'button', className: 'secondary small', textContent: 'Manage',
                onclick: () => document.querySelector<HTMLButtonElement>('[data-tab=conversation]')?.click() }) : undefined)));
    } catch (e) {
        box.replaceChildren(h('p', { className: 'hint', textContent: `Couldn't ask the robot: ${errText(e)}` }));
    }
}

async function loadLog() {
    const which = $<HTMLSelectElement>('pv-log').value;
    const grep = $<HTMLInputElement>('pv-grep').value.trim();
    const pre = $('pv-lines');
    const blocked = which === 'robot' && viaRelay();
    $<HTMLButtonElement>('pv-log-delete').disabled = blocked;
    $('pv-log-delete').title = blocked ? HOME_ONLY : '';
    if (blocked) { pre.textContent = ''; $('pv-log-note').replaceChildren(...lanReason('active', "The robot's log can be read and deleted")); return; }
    $('pv-log-note').textContent = 'Reading…';
    try {
        let lines: string[];
        if (which === 'robot') {
            const id = cfg?.robot?.id;
            if (!id) throw new Error('No robot yet.');
            lines = (await api.privacyRobot(id, { ...ssh(), action: 'log', grep })).lines ?? [];
        } else {
            lines = (await api.privacyLog(which as 'studio' | 'jobs', grep)).lines;
        }
        pre.textContent = lines.join('\n') || '(nothing)';
        pre.scrollTop = pre.scrollHeight;
        $('pv-log-note').textContent = `${lines.length} lines, the last 24 hours${lines.length >= 2000 ? ' (the newest 2000)' : ''}.`;
    } catch (e) {
        pre.textContent = '';
        $('pv-log-note').textContent = `Couldn't read it: ${errText(e)}`;
    }
}

export function initPrivacy() {
    window.addEventListener(ROBOTS_CHANGED, () => void api.config().then((c) => { cfg = c; }).catch(() => {}));
    window.addEventListener('studio:tab', (e) => {
        if ((e as CustomEvent).detail !== 'privacy') return;
        void api.config().then((c) => { cfg = c; void loadLog(); void loadRobot(); void loadLocal(); });
    });
    $('pv-refresh').onclick = () => void loadLog();
    $('pv-robot-refresh').onclick = () => void loadRobot();
    $('pv-local-refresh').onclick = () => void loadLocal();
    $('pv-log').onchange = () => void loadLog();
    $<HTMLInputElement>('pv-grep').onkeydown = (e) => { if (e.key === 'Enter') void loadLog(); };
    $('pv-log-delete').onclick = async () => {
        const which = $<HTMLSelectElement>('pv-log').value;
        if (!(await confirmBox(which === 'robot' ? "Delete the robot's whole log now?" : "Delete Studio's logs now?", 'Delete'))) return;
        try {
            if (which === 'robot') await loadRobot({ action: 'delete-log' });
            else await api.privacyDelete('logs');
            await loadLog();
            void loadLocal();
        } catch (e) { void alertBox(`Couldn't delete them: ${errText(e)}`); }
    };
}
