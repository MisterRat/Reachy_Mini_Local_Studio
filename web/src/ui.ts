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

/** Tabs behind the Settings button, for people who like to tweak everything. */
export const SETTINGS_TABS = ['robots', 'conversation', 'books', 'settings', 'privacy'];
let lastSettingsTab = 'robots';

export function showTab(name: string) {
    if (name === 'settings-home') name = lastSettingsTab;
    const inSettings = SETTINGS_TABS.includes(name);
    if (inSettings) lastSettingsTab = name;
    document.querySelectorAll<HTMLElement>('[role=tab]').forEach((t) =>
        t.setAttribute('aria-selected', String(t.dataset.tab === name)));
    document.querySelectorAll<HTMLElement>('.tab').forEach((t) => show(t, t.id === `tab-${name}`));
    const bar = document.getElementById('settings-bar');
    if (bar) show(bar, inSettings);
    document.getElementById('open-settings')?.classList.toggle('active', inSettings);
    window.dispatchEvent(new CustomEvent('studio:tab', { detail: name }));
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
