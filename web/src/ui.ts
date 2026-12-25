/** Small DOM helpers shared by the tabs. */

export const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;

export function h<K extends keyof HTMLElementTagNameMap>(
    tag: K, props: Partial<HTMLElementTagNameMap[K]> & { dataset?: Record<string, string> } = {},
    ...children: Array<Node | string>
): HTMLElementTagNameMap[K] {
    const { dataset, ...rest } = props;
    const el = Object.assign(document.createElement(tag), rest);
    if (dataset) Object.assign(el.dataset, dataset);
    el.append(...children);
    return el;
}

export function show(el: HTMLElement, visible: boolean) {
    el.classList.toggle('hidden', !visible);
}

export async function copy(text: string, button?: HTMLElement) {
    try {
        await navigator.clipboard.writeText(text);
    } catch {
        // Older WebViews / plain http from another device: fall back to a hidden textarea.
        const ta = h('textarea', { value: text });
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.append(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
    }
    if (button) {
        const old = button.textContent;
        button.textContent = 'Copied';
        setTimeout(() => { button.textContent = old; }, 1200);
    }
}

/** Tell the other tabs the robot list / selected robot changed. */
export const ROBOTS_CHANGED = 'studio:robots-changed';
export const SETTINGS_CHANGED = 'studio:settings-changed';
export const emit = (name: string) => window.dispatchEvent(new Event(name));
export const on = (name: string, fn: () => void) => window.addEventListener(name, fn);

export function errText(e: unknown): string {
    return e instanceof Error ? e.message : String(e);
}

/** An error as a sentence of its own, to follow or be followed by others. */
export const sentence = (text: string) => (/[.!?…]$/.test(text.trim()) ? text.trim() : `${text.trim()}.`);

/** Tabs behind the Settings button, for people who like to tweak everything. */
export const SETTINGS_TABS = ['robots', 'conversation', 'media', 'settings', 'privacy'];
let lastSettingsTab = 'robots';

/** Show a page. "conversation#cv-g-voice" also opens and scrolls to that part of it. */
export function showTab(where: string) {
    let [name = '', part] = where.split('#');
    if (name === 'settings-home') name = lastSettingsTab;
    const inSettings = SETTINGS_TABS.includes(name);
    if (inSettings) lastSettingsTab = name;
    document.querySelectorAll<HTMLElement>('[role=tab]').forEach((t) => {
        const on = t.dataset.tab === name;
        t.setAttribute('aria-selected', String(on));
        t.tabIndex = on ? 0 : -1;
    });
    // One tab of each bar can always be reached with the Tab key, also when none of that bar is showing.
    for (const bar of document.querySelectorAll('[role=tablist]')) {
        if (!bar.querySelector('[tabindex="0"]')) bar.querySelector<HTMLElement>('[role=tab]')!.tabIndex = 0;
    }
    document.querySelectorAll<HTMLElement>('.tab').forEach((t) => show(t, t.id === `tab-${name}`));
    const bar = document.getElementById('settings-bar');
    if (bar) show(bar, inSettings);
    document.getElementById('open-settings')?.classList.toggle('active', inSettings);
    window.dispatchEvent(new CustomEvent('studio:tab', { detail: name }));
    const target = part ? document.getElementById(part) : null;
    if (target) {
        for (let d = target.closest('details'); d; d = d.parentElement?.closest('details') ?? null) d.open = true;
        target.scrollIntoView({ block: 'start' });
    }
}

/** Arrow keys, Home and End move between the tabs of a bar, as people using a keyboard expect. */
export function initTabs() {
    document.querySelectorAll<HTMLElement>('[role=tab]').forEach((t) => { t.onclick = () => showTab(t.dataset.tab!); });
    for (const bar of document.querySelectorAll<HTMLElement>('[role=tablist]')) {
        bar.addEventListener('keydown', (e) => {
            const tabs = [...bar.querySelectorAll<HTMLElement>('[role=tab]')];
            const at = tabs.indexOf(document.activeElement as HTMLElement);
            const to = ({ ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: tabs.length - 1 } as Record<string, number>)[e.key];
            if (to === undefined || at < 0) return;
            e.preventDefault();
            const next = tabs[(to + tabs.length) % tabs.length]!;
            showTab(next.dataset.tab!);
            next.focus();
        });
    }
    // Links to another page of Studio, also those made while it runs.
    document.addEventListener('click', (e) => {
        const a = (e.target as Element | null)?.closest<HTMLElement>('[data-goto]');
        if (a) { e.preventDefault(); showTab(a.dataset.goto!); }
    });
}

/** A link to a page (or a part of it) inside a sentence. */
export function goto(text: string, where: string): HTMLElement {
    const a = h('a', { href: '#' }, text);
    a.dataset.goto = where;
    return a;
}

/** Say why a control is greyed out (or, with nothing, that it isn't). */
export function why(id: string, ...said: Array<Node | string>) {
    $(id).replaceChildren(...said);
    show($(id), said.length > 0);
}

/**
 * In-page replacements for prompt()/confirm()/alert(): not every desktop
 * WebView (macOS WKWebView, some Linux ones) implements the native dialogs.
 */
function modal(message: string, opts: { input?: boolean; cancel?: boolean; ok?: string }): Promise<string | null> {
    return new Promise((resolve) => {
        const dlg = h('dialog', { className: 'modal' });
        const input = h('input', { type: 'text', autocomplete: 'off' });
        const ok = h('button', { type: 'submit' }, opts.ok ?? 'OK');
        const cancel = h('button', { type: 'button', className: 'secondary' }, 'Cancel');
        const form = h('form', { method: 'dialog', className: 'card' },
            h('p', { className: 'pre' }, message), ...(opts.input ? [input] : []),
            h('div', { className: 'row' }, ok, ...(opts.cancel ? [cancel] : [])));
        dlg.append(form);
        document.body.append(dlg);
        let result: string | null = null;
        form.onsubmit = () => { result = opts.input ? input.value : 'ok'; };
        cancel.onclick = () => dlg.close();
        dlg.onclose = () => { dlg.remove(); resolve(result); };
        dlg.showModal();
        (opts.input ? input : ok).focus();
    });
}

export const ask = (message: string) => modal(message, { input: true, cancel: true });
export const confirmBox = async (message: string, ok = 'OK') => (await modal(message, { cancel: true, ok })) !== null;
export const alertBox = async (message: string) => { await modal(message, {}); };

/** Studio can't follow a task any more: stop its "working…" badge from spinning for ever. */
export function lostTrack(badge: HTMLElement) {
    if (!badge.classList.contains('busy')) return;
    badge.textContent = 'lost track';
    badge.className = 'pill err';
}

// ------------------------------------------------------------ busy buttons

let lastPressed: HTMLElement | null = null;
let lastPressedAt = 0;
document.addEventListener('click', (e) => {
    const el = (e.target as HTMLElement | null)?.closest<HTMLElement>('button, label');
    // A confirmation box's own buttons don't count: the button that opened it does.
    if (el && !el.closest('dialog')) { lastPressed = el; lastPressedAt = Date.now(); }
    // Show the press a moment, also after a quick click or Enter.
    const button = (e.target as HTMLElement | null)?.closest<HTMLElement>('button, a.button');
    if (button) {
        button.classList.add('pressed');
        setTimeout(() => button.classList.remove('pressed'), 220);
    }
}, true);

/** Show a spinner on the button (or switch) the user just pressed, until the returned function is called.
 *  A task that started without a press (or after a confirmation) still marks the button pressed for it. */
export function working(el: HTMLElement | null = null): () => void {
    el ??= Date.now() - lastPressedAt < 60_000 ? lastPressed : null;
    if (!el || !el.isConnected) return () => {};
    el.classList.add('working');
    el.setAttribute('aria-busy', 'true');
    return () => { el.classList.remove('working'); el.removeAttribute('aria-busy'); };
}
