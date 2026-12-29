/** Books for Reachy to read aloud: from a file or a Calibre library, onto the robot. */

import { api, type BookPreview, type CalibreView, type Job, type RobotBook } from './api.js';
import { viaRelay } from './lan.js';
import { $, ROBOTS_CHANGED, confirmBox, errText, h, on, show, working } from './ui.js';

const input = (id: string) => $<HTMLInputElement>(id);
let robotId: string | null = null;
let there: RobotBook[] | null = null;
let preview: BookPreview | null = null;
let busy = false;
let shownCalibre: CalibreView | null = null;

function note(id: string, text: string, error = false) {
    $(id).textContent = text;
    $(id).className = error ? 'error' : 'hint';
}

/** Run a robot task to its end; the books on the robot then, or null (and why, in *where*). */
async function task(action: string, extra: Record<string, string>, where: string): Promise<boolean> {
    if (busy) return false;
    if (!robotId) { note(where, 'No robot yet: add it under Robots.', true); return false; }
    busy = true;
    const done = working();
    try {
        const ssh = { sshUser: input('ssh-user').value || 'pollen', sshPassword: input('ssh-pass').value };
        const id = (await api.daemon(robotId, { action, ...ssh, ...extra })).job;
        let since = 0;
        for (;;) {
            const job: Job = await api.job(id, since);
            since = job.next;
            if (job.lines.length && job.state === 'running') note(where, job.lines[job.lines.length - 1]!);
            if (job.state === 'failed') throw new Error(job.error?.split('\n')[0] ?? 'It failed.');
            if (job.state !== 'running') {
                there = (job.result as { books: RobotBook[] }).books;
                renderRobot();
                note(where, '');
                return true;
            }
            await new Promise((r) => setTimeout(r, 500));
        }
    } catch (e) {
        note(where, errText(e), true);
        return false;
    } finally {
        done();
        busy = false;
    }
}

const by = (author: string) => (author ? ` ${author}` : '');

function renderRobot() {
    if (!there) return;
    $('bk-robot').replaceChildren(...(there.length ? there.map((b) => {
        const remove = h('button', { type: 'button', className: 'secondary small', title: `Delete ${b.title} from the robot` }, 'Delete');
        remove.onclick = async () => {
            if (await confirmBox(`Delete "${b.title}" and your place in it from the robot?`, 'Delete')) await task('book-delete', { book: b.id }, 'book-note');
        };
        const place = b.chapter ? `chapter ${b.chapter} of ${b.chapters}` : 'not started';
        return h('div', { className: 'item' }, h('strong', {}, b.title), h('span', { className: 'hint' }, `${by(b.author)} · ${place}`),
            h('span', { className: 'spacer' }), remove);
    }) : [h('p', { className: 'hint' }, 'No books yet.')]));
}

function showPreview(p: BookPreview | null) {
    preview = p;
    show($('bk-preview'), !!p);
    if (!p) return;
    input('bk-title').value = p.title;
    input('bk-author').value = p.author;
    const time = p.minutes < 90 ? `${p.minutes} minutes` : `${Math.round(p.minutes / 60)} hours`;
    const named = p.chapters.filter(Boolean);
    $('bk-about').textContent = `${p.chapters.length} chapter${p.chapters.length === 1 ? '' : 's'}, about ${time} aloud.`
        + (named.length ? ` ${named.slice(0, 4).join(' · ')}${named.length > 4 ? ' …' : ''}` : '');
    $('bk-start').textContent = p.start;
    $('bk-middle').textContent = p.middle;
    $('bk-preview').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

async function open(get: () => Promise<BookPreview>, where: string) {
    note(where, 'Opening the book…');
    showPreview(null);
    try {
        const p = await get();
        note(where, '');
        showPreview(p);
    } catch (e) {
        note(where, errText(e), true);
    }
}

// ------------------------------------------------------------------ Calibre

async function calibre(offset = 0) {
    const before = offset ? shownCalibre?.books ?? [] : [];
    if (input('calibre-url').value) note('calibre-note', 'Asking Calibre…');
    let v: CalibreView;
    try {
        v = await api.calibre(input('calibre-q').value, $<HTMLSelectElement>('calibre-library').value, offset);
    } catch (e) {
        note('calibre-note', errText(e), true);
        return;
    }
    if (!input('calibre-url').value) input('calibre-url').value = v.url;
    if (!input('calibre-user').value) input('calibre-user').value = v.user;
    input('calibre-pass').placeholder = v.passwordSet ? 'saved' : '';
    note('calibre-note', v.error ?? '', !!v.error);
    show($('calibre-on'), !!v.libraries);
    if (!v.libraries) return;
    const books = [...before, ...(v.books ?? [])];
    shownCalibre = { ...v, books };
    const pick = $<HTMLSelectElement>('calibre-library');
    pick.replaceChildren(...Object.entries(v.libraries).map(([id, name]) => new Option(name, id)));
    pick.value = v.library!;
    $('calibre-books').replaceChildren(...(books.length ? books.map((b) => {
        const add = h('button', { type: 'button', className: 'secondary small', disabled: !b.format }, 'Open');
        add.title = b.format ? `Open the ${b.format} of ${b.title}` : 'Reachy reads ePub, PDF and text: convert it in Calibre first';
        add.onclick = () => void open(() => api.calibreOpen(b.id, v.library!), 'calibre-note');
        return h('div', { className: 'item' }, h('strong', {}, b.title), h('span', { className: 'hint' }, `${by(b.author)}${b.series ? ` · ${b.series}` : ''}`),
            h('span', { className: 'spacer' }), h('span', { className: 'hint' }, b.formats.join(', ')), add);
    }) : [h('p', { className: 'hint' }, 'Nothing found.')]));
    show($('calibre-more'), books.length < (v.total ?? 0));
}

export function initBooks() {
    $('bk-choose').onclick = () => input('bk-file').click();
    input('bk-file').onchange = () => {
        const file = input('bk-file').files?.[0];
        input('bk-file').value = '';
        if (file) void open(() => api.bookOpen(file), 'bk-add-note');
    };
    $('bk-cancel').onclick = () => showPreview(null);
    $('bk-add').onclick = async () => {
        if (!preview) return;
        const title = input('bk-title').value.trim() || preview.title;
        if (await task('book-add', { book: preview.id, title, author: input('bk-author').value.trim() }, 'bk-add-note')) {
            showPreview(null);
            note('bk-add-note', `${title} is on Reachy. Say: "Read me ${title}."`);
        }
    };
    $('bk-refresh').onclick = () => void task('books', {}, 'book-note');
    $('cal-form').onsubmit = async (e) => {
        e.preventDefault();
        const password = input('calibre-pass').value;
        try {
            await api.calibreSet({ url: input('calibre-url').value.trim(), user: input('calibre-user').value.trim(), ...(password ? { password } : {}) });
        } catch (err) { note('calibre-note', errText(err), true); return; }
        input('calibre-pass').value = '';
        await calibre();
    };
    $('calibre-search').onsubmit = (e) => { e.preventDefault(); void calibre(); };
    $('calibre-library').onchange = () => void calibre();
    $('calibre-more').onclick = () => void calibre(shownCalibre?.books?.length ?? 0);
    on(ROBOTS_CHANGED, () => { there = null; });
    window.addEventListener('studio:tab', (e) => {
        if ((e as CustomEvent<string>).detail !== 'media') return;
        void (async () => {
            const cfg = await api.config().catch(() => null);
            const id = cfg?.robot?.id ?? null;
            if (id !== robotId) { robotId = id; there = null; }
            if (!there && !viaRelay()) await task('books', {}, 'book-note');
        })();
        if (!shownCalibre) void calibre();
    });
}
