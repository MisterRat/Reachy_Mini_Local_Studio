/**
 * Copy and paste for Studio's window. The desktop window has no right-click
 * menu of its own, so this adds a small one: Copy for selected text, Cut and
 * Paste in text boxes. Ctrl+C / Ctrl+V work as usual too.
 */

import { copy, h } from './ui.js';

type Field = HTMLInputElement | HTMLTextAreaElement;

function isField(el: EventTarget | null): el is Field {
    if (el instanceof HTMLTextAreaElement) return !el.readOnly && !el.disabled;
    return el instanceof HTMLInputElement && !el.readOnly && !el.disabled
        && ['text', 'search', 'url', 'email', 'number', ''].includes(el.type);
}

function selectedText(field: Field | null): string {
    if (field && field.selectionStart !== null && field.selectionEnd !== null) {
        return field.value.slice(field.selectionStart, field.selectionEnd);
    }
    return window.getSelection()?.toString() ?? '';
}

/** Put *text* into *field* where the cursor is, as if typed. */
export function insertText(field: Field, text: string) {
    field.focus();
    const start = field.selectionStart ?? field.value.length;
    const end = field.selectionEnd ?? start;
    field.setRangeText(text, start, end, 'end');
    field.dispatchEvent(new Event('input', { bubbles: true }));
}

export function initEditMenu() {
    const menu = h('div', { className: 'edit-menu hidden' });
    menu.setAttribute('role', 'menu');
    document.body.append(menu);
    const close = () => menu.classList.add('hidden');

    const item = (label: string, action: () => void | Promise<void>) => {
        const b = h('button', { type: 'button', textContent: label });
        b.addEventListener('mousedown', (e) => e.preventDefault()); // keep the selection
        b.addEventListener('click', async () => { close(); await action(); });
        return b;
    };

    document.addEventListener('contextmenu', (e) => {
        const field = isField(e.target) ? e.target : null;
        const text = selectedText(field);
        if (!field && !text) return; // nothing to offer here
        e.preventDefault();
        menu.replaceChildren();
        if (text) menu.append(item('Copy', () => copy(text)));
        if (field && text) {
            menu.append(item('Cut', async () => { await copy(text); insertText(field, ''); }));
        }
        if (field) {
            menu.append(item('Paste', async () => {
                try {
                    insertText(field, await navigator.clipboard.readText());
                } catch {
                    field.focus();
                    field.placeholder = 'Press Ctrl+V to paste';
                }
            }));
        }
        menu.classList.remove('hidden');
        const { innerWidth: w, innerHeight: hgt } = window;
        const r = menu.getBoundingClientRect();
        menu.style.left = `${Math.min(e.clientX, w - r.width - 4)}px`;
        menu.style.top = `${Math.min(e.clientY, hgt - r.height - 4)}px`;
    });
    document.addEventListener('mousedown', (e) => { if (!menu.contains(e.target as Node)) close(); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });
    window.addEventListener('blur', close);
    window.addEventListener('scroll', close, true);
}
