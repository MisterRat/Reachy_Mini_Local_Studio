/**
 * Quick settings: changes wait for the section's Save button.
 *
 * Each section marked `data-save` gets a Save button. A change to one of its
 * settings is held (the control shows the new value) until Save, which then
 * applies the held changes through the controls' own handlers, as if they had
 * just been made, and says "Saved." only when they all report success (`saving`).
 * Controls marked `data-live` (volume, microphone) still act at
 * once. Controls sharing a `data-save-group` are saved by one of them (they are
 * stored together).
 */

import { $, errText, h } from './ui.js';

const held = new Map<HTMLElement, Set<HTMLElement>>(); // section -> changed controls
let releasing = false;
let outcomes: Array<Promise<string>> = [];

/** A control's handler reports how its change went: what went wrong, or nothing. */
export function saving(work: Promise<string | void>): void {
    const outcome = work.then((text) => text ?? '', errText);
    if (releasing) outcomes.push(outcome);
}

/** Whether a change to *el* waits for Save: then it must not be refreshed from the robot. */
export function isHeld(el: HTMLElement): boolean {
    return !!held.get(sectionOf(el) ?? el)?.has(el);
}

function sectionOf(el: Element): HTMLElement | null {
    return el.closest<HTMLElement>('#tab-quick section[data-save]');
}

function mark(section: HTMLElement) {
    const changed = held.get(section)?.size ?? 0;
    const button = section.querySelector<HTMLButtonElement>('.quick-save button');
    const note = section.querySelector<HTMLElement>('.quick-save .hint');
    if (button) button.disabled = changed === 0;
    if (note && changed) { note.textContent = 'Unsaved changes'; note.classList.remove('error-text'); }
}

async function save(section: HTMLElement) {
    const changed = [...(held.get(section) ?? [])];
    held.delete(section);
    const groups = new Set<string>();
    releasing = true;
    outcomes = [];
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
    const waiting = outcomes;
    mark(section);
    const note = section.querySelector<HTMLElement>('.quick-save .hint')!;
    const say = (text: string, bad = false) => {
        note.textContent = text;
        note.classList.toggle('error-text', bad);
    };
    say('Saving…');
    const problems = [...new Set((await Promise.all(waiting)).filter(Boolean))];
    if (held.get(section)?.size) { // changed again meanwhile
        if (problems.length) say(`Not saved: ${problems.join(' ')} There are newer unsaved changes too.`, true);
        else mark(section);
        return;
    }
    if (problems.length) { say(`Not saved: ${problems.join(' ')}`, true); return; }
    say('Saved.');
    setTimeout(() => { if (note.textContent === 'Saved.') note.textContent = ''; }, 2500);
}

export function initQuickSave() {
    for (const section of document.querySelectorAll<HTMLElement>('#tab-quick section[data-save]')) {
        const button = h('button', { type: 'button', textContent: 'Save', disabled: true });
        button.onclick = () => void save(section);
        const note = h('span', { className: 'hint' });
        note.setAttribute('role', 'status');
        section.insertBefore(h('div', { className: 'row quick-save' }, button, note), section.querySelector('.after-save'));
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
        window.dispatchEvent(new CustomEvent('studio:held', { detail: el })); // the theme shows itself at once
    }, true);
    $('tab-quick').addEventListener('keydown', (e) => {
        // Enter in a text box saves its section, like a form.
        const el = e.target as HTMLElement;
        if (e.key === 'Enter' && el instanceof HTMLInputElement && el.type !== 'checkbox') {
            el.dispatchEvent(new Event('change', { bubbles: true }));
            const section = sectionOf(el);
            if (section) void save(section);
        }
    });
}
