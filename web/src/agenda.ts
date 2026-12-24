/** Timers, alarms, reminders and lists: kept by the robot itself (its /api/agenda), shown and changed here. */

import { ApiError, api } from './api.js';
import { $, ROBOTS_CHANGED, confirmBox, errText, h, on, show } from './ui.js';

interface Item {
    id: string; kind: 'timer' | 'alarm' | 'reminder'; label: string; due: number; days: number[];
    state: 'waiting' | 'ringing' | 'missed'; seconds_left: number;
}
interface Agenda { revision: number; items: Item[]; ringing: boolean; lists: Record<string, Array<{ id: string; text: string }>> }

const KIND = { timer: 'Timer', alarm: 'Alarm', reminder: 'Reminder' };
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const REPEAT: Record<string, number[]> = { once: [], daily: [0, 1, 2, 3, 4, 5, 6], weekdays: [0, 1, 2, 3, 4], weekends: [5, 6] };

let agenda: Agenda | null = null;
let fetchedAt = 0;
let shown = ''; // what the page shows now: redrawn only when that changes, so typing and focus survive
let openList = '';

const box = (id: string) => $<HTMLInputElement>(id);
const visible = () => !document.hidden && !$('tab-control').classList.contains('hidden') 
    && $('agenda').offsetParent !== null && $<HTMLDetailsElement>('agenda').open;

export function span(seconds: number): string {
    const s = Math.max(0, Math.round(seconds));
    const [hours, minutes] = [Math.floor(s / 3600), Math.floor(s / 60) % 60];
    const two = (n: number) => String(n).padStart(2, '0');
    return hours ? `${hours}:${two(minutes)}:${two(s % 60)}` : `${minutes}:${two(s % 60)}`;
}

function when(item: Item): string {
    if (item.state === 'ringing') return 'ringing now';
    const due = new Date(item.due * 1000);
    const day = due.toDateString() === new Date().toDateString() ? 'today' : due.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'short' });
    const time = due.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
    if (item.state === 'missed') return `missed (${day}, ${time}): Reachy will say so when it sees or hears someone`;
    const every = item.days.length === 7 ? ', every day' : item.days.length ? `, every ${item.days.map((d) => DAYS[d]).join(', ')}` : '';
    return `${day}, ${time}${every}`;
}

function note(text: string, error = false) {
    $('agenda-note').textContent = text;
    $('agenda-note').className = error ? 'error' : 'hint';
}

/** Change something, then show what the robot has now. */
async function change(method: 'POST' | 'DELETE', path: string, body?: unknown): Promise<boolean> {
    try {
        await api.robotCall(method, `agenda${path}`, body);
        note('');
        return true;
    } catch (e) {
        note(errText(e), true);
        return false;
    } finally {
        await load();
    }
}

function render() {
    if (!agenda) return;
    const now = JSON.stringify([agenda.revision, agenda.items.map((i) => i.id + i.state), openList]);
    if (now !== shown) {
        shown = now;
        show($('agenda-ringing'), agenda.ringing);
        $('agenda-items').replaceChildren(...(agenda.items.length ? agenda.items.map((i) => {
            const remove = h('button', { type: 'button', className: 'secondary small', title: `Delete this ${i.kind}` }, 'Delete');
            remove.onclick = async () => {
                if (i.days.length && !(await confirmBox(`Delete this ${i.kind}? It won't ring on any day any more.`, 'Delete'))) return;
                await change('DELETE', `/items/${i.id}`);
            };
            const left = h('span', { className: 'pill' });
            if (i.kind === 'timer' && i.state === 'waiting') left.dataset.due = i.id; else left.classList.add('hidden');
            return h('div', { className: `item${i.state === 'ringing' ? ' selected' : ''}` }, h('strong', {}, i.label || KIND[i.kind]),
                h('span', { className: 'hint' }, ` ${i.label ? `${KIND[i.kind]}, ` : ''}${when(i)}`), h('span', { className: 'spacer' }), left, remove);
        }) : [h('p', { className: 'hint' }, 'Nothing set. Ask Reachy ("Ten minutes for the pasta"), or add one here.')]));

        const names = Object.keys(agenda.lists);
        if (!names.includes(openList)) openList = names[0] ?? '';
        const pick = $<HTMLSelectElement>('list-pick');
        pick.replaceChildren(...names.map((n) => new Option(`${n} (${agenda!.lists[n]!.length})`, n)));
        pick.value = openList;
        for (const id of ['list-pick', 'list-copy', 'list-delete']) show($(id), names.length > 0);
        const entries = agenda.lists[openList] ?? [];
        $('list-entries').replaceChildren(...entries.map((e) => {
            const done = h('button', { type: 'button', className: 'secondary small', title: `Take ${e.text} off the list` }, 'Done');
            done.onclick = () => void change('POST', '/lists/remove', { name: openList, entry: e.id });
            return h('div', { className: 'item' }, h('span', {}, e.text), h('span', { className: 'spacer' }), done);
        }));
        if (names.length && !entries.length) $('list-entries').append(h('p', { className: 'hint' }, 'This list is empty.'));
    }
    const passed = (Date.now() - fetchedAt) / 1000;
    document.querySelectorAll<HTMLElement>('#agenda-items [data-due]').forEach((el) => {
        const item = agenda!.items.find((i) => i.id === el.dataset.due);
        if (item) el.textContent = span(item.seconds_left - passed);
    });
}

async function load() {
    try {
        agenda = await api.robot<Agenda>('agenda');
        fetchedAt = Date.now();
        show($('agenda-body'), true);
        if ($('agenda-off').textContent) $('agenda-off').textContent = '';
        render();
    } catch (e) {
        agenda = null;
        shown = '';
        show($('agenda-body'), false);
        $('agenda-off').textContent = e instanceof ApiError && e.status === 404
            ? 'Needs newer robot software: Quick settings, This robot.' : 'Reachy is not reachable right now.';
    }
}

/** Length or time, whichever the chosen kind needs. */
function showFields() {
    const timer = $<HTMLSelectElement>('agenda-kind').value === 'timer';
    show($('agenda-minutes').closest('label')!, timer);
    show($('agenda-at').closest('label')!, !timer);
    show($('agenda-repeat').closest('label')!, !timer);
}

async function add() {
    const kind = $<HTMLSelectElement>('agenda-kind').value;
    const label = box('agenda-label').value.trim();
    const body: Record<string, unknown> = { kind, label };
    if (kind === 'timer') {
        const minutes = Number(box('agenda-minutes').value.replace(',', '.'));
        if (!(minutes > 0)) { note('How many minutes?', true); return; }
        body.seconds = minutes * 60;
    } else {
        const at = box('agenda-at').value;
        if (!at) { note('At what time?', true); return; }
        const days = REPEAT[$<HTMLSelectElement>('agenda-repeat').value] ?? [];
        body.tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
        if (days.length) Object.assign(body, { at, days });
        else {
            const due = new Date();
            const [hour, minute] = at.split(':').map(Number);
            due.setHours(hour!, minute!, 0, 0);
            if (due.getTime() <= Date.now()) due.setDate(due.getDate() + 1); // the next time it is that late
            const two = (n: number) => String(n).padStart(2, '0');
            body.at = `${due.getFullYear()}-${two(due.getMonth() + 1)}-${two(due.getDate())}T${at}`;
        }
    }
    if (await change('POST', '/items', body)) box('agenda-label').value = '';
}

async function addEntries() {
    const typed = box('list-new').value.split(',').map((t) => t.trim()).filter(Boolean);
    const name = box('list-name').value.trim() || openList || 'Shopping';
    if (!typed.length) return;
    openList = Object.keys(agenda?.lists ?? {}).find((n) => n.toLowerCase() === name.toLowerCase()) ?? name;
    if (await change('POST', '/lists/add', { name, entries: typed })) {
        box('list-new').value = '';
        box('list-name').value = '';
    }
}

export function initAgenda() {
    $('agenda-kind').onchange = showFields;
    showFields();
    $('agenda-add').onsubmit = (e) => { e.preventDefault(); void add(); };
    $('list-add').onsubmit = (e) => { e.preventDefault(); void addEntries(); };
    $('agenda-stop').onclick = () => void change('POST', '/stop', {});
    $('agenda-snooze').onclick = () => void change('POST', '/snooze', { minutes: 10 });
    $<HTMLSelectElement>('list-pick').onchange = () => { openList = $<HTMLSelectElement>('list-pick').value; render(); };
    $('list-copy').onclick = () => {
        const text = (agenda?.lists[openList] ?? []).map((e) => e.text).join('\n');
        void navigator.clipboard.writeText(text).then(() => note('Copied.'), () => note("Couldn't copy it.", true));
    };
    $('list-delete').onclick = async () => {
        if (openList && await confirmBox(`Delete the list "${openList}" and everything on it?`, 'Delete')) {
            await change('POST', '/lists/remove', { name: openList });
        }
    };
    $('agenda').addEventListener('toggle', () => { if (visible()) void load(); });
    on(ROBOTS_CHANGED, () => { if (visible()) void load(); });
    window.addEventListener('studio:tab', () => { if (visible()) void load(); });
    setInterval(() => { if (visible()) void load(); }, 4000);
    setInterval(() => { if (visible() && agenda) render(); }, 1000);
    if (visible()) void load();
}
