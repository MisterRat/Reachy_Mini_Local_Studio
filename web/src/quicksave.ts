/**
 * Quick settings: changes wait for the section's Save button.
 *
 * Each section marked `data-save` gets a Save button. A change to one of its
 * settings is held (the control shows the new value) until Save, which then
 * applies the held changes through the controls' own handlers, as if they had
 * just been made. Controls marked `data-live` (volume, microphone) still act at
 * once. Controls sharing a `data-save-group` are saved by one of them (they are
 * stored together).
 */

import { $, h } from './ui.js';

const held = new Map<HTMLElement, Set<HTMLElement>>(); // section -> changed controls
let releasing = false;

function sectionOf(el: Element): HTMLElement | null {
    return el.closest<HTMLElement>('#tab-quick section[data-save]');
}

function mark(section: HTMLElement) {
    const changed = held.get(section)?.size ?? 0;
    const button = section.querySelector<HTMLButtonElement>('.quick-save button');
    const note = section.querySelector<HTMLElement>('.quick-save .hint');
    if (button) button.disabled = changed === 0;
    if (note && changed) note.textContent = 'Unsaved changes';
}

function save(section: HTMLElement) {
    const changed = [...(held.get(section) ?? [])];
    held.delete(section);
    const groups = new Set<string>();
    releasing = true;
    try {
        for (const el of changed) {
            const group = el.dataset.saveGroup;
            if (group) {
                if (groups.has(group)) continue;
                groups.add(group);
            }
            el.dispatchEvent(new Event('change', { bubbles: true }));
        }
    } finally {
        releasing = false;
    }
    mark(section);
    const note = section.querySelector<HTMLElement>('.quick-save .hint');
    if (note) {
        note.textContent = 'Saved.';
        setTimeout(() => { if (note.textContent === 'Saved.') note.textContent = ''; }, 2500);
    }
}

export function initQuickSave() {
    for (const section of document.querySelectorAll<HTMLElement>('#tab-quick section[data-save]')) {
        const button = h('button', { type: 'button', textContent: 'Save', disabled: true });
        button.onclick = () => save(section);
        section.append(h('div', { className: 'row quick-save' }, button, h('span', { className: 'hint' })));
    }
    // Capture phase: runs before the controls' own handlers, which then only run on Save.
    document.addEventListener('change', (e) => {
        if (releasing) return;
        const el = e.target as HTMLElement | null;
        if (!el || el.closest('[data-live]') || !(el instanceof HTMLInputElement || el instanceof HTMLSelectElement
            || el instanceof HTMLTextAreaElement) || el.type === 'file') return;
        const section = sectionOf(el);
        if (!section) return;
        e.stopImmediatePropagation();
        if (!held.has(section)) held.set(section, new Set());
        held.get(section)!.add(el);
        mark(section);
    }, true);
    $('tab-quick').addEventListener('keydown', (e) => {
        // Enter in a text box saves its section, like a form.
        const el = e.target as HTMLElement;
        if (e.key === 'Enter' && el instanceof HTMLInputElement && el.type !== 'checkbox') {
            el.dispatchEvent(new Event('change', { bubbles: true }));
            const section = sectionOf(el);
            if (section) save(section);
        }
    });
}
