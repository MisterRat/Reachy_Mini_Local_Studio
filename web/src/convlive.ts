// The conversation app's own settings, live, while Reachy talks on its own: personalities,
// voice (any text: your voice server's names or mixes like "af_bella(.1)+zf_xiaoni(.9)"),
// language, memory, camera, gestures; and what Reachy hears and says, in the chat.
//
// Everything goes through the app's JSON-RPC methods over Studio's live link to the
// robot (link.ts), with the robot's access token. These work while the app runs.

import { prefs } from './prefs.js';
import { onLink, onNote, rpc } from './link.js';
import { isTalking } from './conversation.js';
import { parseTags } from './expressions.js';
import { api } from './api.js';
import { isHeld, saving } from './quicksave.js';
import { $, ROBOTS_CHANGED, confirmBox, errText, h, on, show, working } from './ui.js';

type AddMessage = (kind: 'user' | 'assistant' | 'tool' | 'error' | 'pending', text: string) => HTMLElement;

interface Choices { choices: string[]; current: string; startup: string; locked: boolean; locked_to: string | null }
interface Personality {
    name: string; instructions: string; greeting: string; voice: string; uses_default_voice: boolean;
    available_tools: string[]; enabled_tools: string[]; answers_to?: string[];
    /** The app's id for its picture; its own name when it has a picture of its own. */
    avatar_id?: string;
}
interface Ignored { name: string; enabled: boolean; personality: string; answers_to: string[];
    ignored: Array<{ text: string; at: number; suggestion: string | null }> }
interface Hearing { name: string; quality: string; sounds?: string }
interface AllPersonalities extends Omit<Choices, 'choices'> { personalities: Personality[]; done?: { value?: string } }
interface Status {
    personality: string | null; voice: string; language: string; memory_enabled: boolean;
    gestures_enabled: boolean; gestures_level: string; vision_enabled: boolean; voice_speed?: number;
}
interface Language { language: string; default_language: string; choices: Array<{ code: string; label?: string; name?: string }> }
interface Person { id: string; name: string; details: string[]; first_seen: number; last_seen: number; times_seen: number; faceprints: number;
    /** Newer conversation app only. */
    household?: boolean; messages?: Array<{ id: string; text: string; from: string; not_before: number }>; topics?: Array<{ id: string; text: string; ask_on: string }> }
interface People { people: Person[]; enabled: boolean; models_ready: boolean; watching: boolean; error: string | null }

export const GESTURE_LEVELS: Record<string, string> = {
    when_necessary: 'Only when needed', when_sure: 'When it is sure',
    when_unsure: 'Also when unsure', every_sentence: 'Every sentence',
};

let addMessage: AddMessage = () => document.createElement('div');
let all: AllPersonalities | null = null;
let loaded = false;
const store = prefs;

/** The default personality's name as the app lists it, in words people use. */
export function personalityLabel(name: string): string {
    if (!name || name === 'default') return 'Default';
    return name.replace(/^user_personalities\//, '').replace(/[_-]+/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
}

const live = () => isTalking();

function note(id: string, text: string, error = false) {
    const el = $(id);
    el.textContent = text;
    el.className = error ? 'hint error-text' : 'hint';
}

function fail(id: string) {
    return (e: unknown) => note(id, errText(e), true);
}

/** The personality in use, for the typed chat and its welcome. */
export interface Persona { name: string; label: string; instructions: string; voice: string; picture: string }

function tellPersona() {
    const p = all?.personalities.find((x) => x.name === all!.startup);
    if (!p) return;
    window.dispatchEvent(new CustomEvent<Persona>('studio:personality', { detail: {
        name: p.name, label: personalityLabel(p.name), instructions: p.instructions,
        voice: p.uses_default_voice ? '' : p.voice, picture: icons.get(p.name) ?? '',
    } }));
}

/** Show or hide the live controls: they only work while the app runs. */
function setAvailable(up: boolean) {
    show($('cv-live'), up);
    for (const id of ['q-live-off', 'cv-live-off']) show($(id), !up);
    $<HTMLInputElement>('q-camera').disabled = !up;
    show($('cv-people-live'), up);
    show($('cv-people-off'), !up);
    if (!up) loaded = false;
}

// ------------------------------------------------------------------ personalities
//
// Kept in Studio's settings file (shared by all robots); every call brings the robot's
// copy in line first. These go over SSH, so they work with the app stopped too.

function ssh() {
    const user = document.getElementById('ssh-user') as HTMLInputElement | null;
    const pass = document.getElementById('ssh-pass') as HTMLInputElement | null;
    return { sshUser: user?.value || 'pollen', sshPassword: pass?.value || '' };
}

/** Keep a change just made through the app (language, gestures, camera) in Studio's master copy. */
function keep() {
    void robotId().then((id) => (id ? api.keepAppSettings(id, ssh()) : null)).catch(() => { /* kept at the next sync */ });
}

async function robotId(): Promise<string | null> {
    const c = await api.config().catch(() => null);
    return c?.robot && c.robot.connection !== 'relay' ? c.robot.id : null;
}

async function personalityCall(op: string, params: Record<string, unknown> = {}): Promise<AllPersonalities> {
    const id = await robotId();
    if (!id) throw new Error('Personalities need a robot on your network.');
    return api.personalities<AllPersonalities>(id, { op, params, ...ssh() });
}

let loadingPersonalities: Promise<void> | null = null;

/** Load the personalities (and bring the robot's copy in line with Studio's). */
function loadPersonalities(): Promise<void> {
    loadingPersonalities ??= (async () => {
        if (!(await robotId())) { loadingPersonalities = null; return; }
        try {
            all = await personalityCall('all');
            fillPersonalities(all, all.startup);
            note('q-personality-note', '');
            if (!editingVoice()) void loadVoices(); // never while a custom voice is being typed
        } catch (e) {
            note('q-personality-note', `Couldn't read the personalities: ${errText(e)}`, true);
            note('cv-p-note', `Couldn't read the personalities: ${errText(e)}`, true);
        } finally {
            loadingPersonalities = null;
        }
    })();
    return loadingPersonalities;
}

/** The voices your voice server has (the box stays editable for mixes like af_bella(.4)+am_adam(.6)). */
async function loadVoices() {
    const served = await api.voices().catch(() => ({ voices: [] as string[], error: null }));
    const fromApp = served.voices.length || !live() ? [] : await rpc<string[]>('voices.list').catch(() => [] as string[]);
    const names = served.voices.length ? served.voices : fromApp;
    $('cv-voices').replaceChildren(...names.map((v) => h('option', { value: v })));
    voiceChoices = names;
    syncVoicePick(editingVoice()); // started typing one meanwhile: leave the box alone
    $('cv-p-voice-note').textContent = served.voices.length
        ? `${served.voices.length} voices on your voice server; pick one or type a mix.`
        : served.error ?? '';
}

/** Make *name* the personality Reachy uses: now if it is talking, and from its next start. */
async function choosePersonality(name: string, noteId: string): Promise<boolean> {
    note(noteId, `Switching to ${personalityLabel(name)}…`);
    try {
        all = await personalityCall('choose', { name });
        let said = `Reachy uses ${personalityLabel(name)} from now on.`;
        if (live()) {
            try {
                const r = await rpc<{ status?: string }>('personalities.apply', { name, persist: false }, 60000);
                said = r.status ?? said;
            } catch (e) { // kept all the same: only the conversation going on now stays as it was
                said = `${personalityLabel(name)} is saved. Reachy uses it the next time it starts talking on its own (${errText(e).replace(/[.]$/, '')}).`;
            }
        }
        fillPersonalities(all, all.startup);
        note(noteId, said);
        return true;
    } catch (e) {
        note(noteId, errText(e), true);
        return false;
    }
}

// ------------------------------------------------------------------ loading

async function loadAll() {
    if (!live()) { setAvailable(false); return; }
    setAvailable(true);
    try {
        const [status, lang] = await Promise.all([
            rpc<Status>('conversation.status'),
            rpc<Language>('language.get'),
        ]);
        void refreshMissed();
        // Language.
        for (const id of ['cv-language']) {
            const sel = $<HTMLSelectElement>(id);
            sel.replaceChildren(h('option', { value: 'auto', textContent: 'Detect it' }),
                ...lang.choices.map((c) => h('option', { value: c.code, textContent: c.label ?? c.name ?? c.code })));
            sel.value = lang.language || 'auto';
        }
        // Switches.
        $<HTMLInputElement>('cv-camera').checked = !!status.vision_enabled;
        if (!isHeld($('q-camera'))) $<HTMLInputElement>('q-camera').checked = !!status.vision_enabled;
        $<HTMLInputElement>('cv-gestures').checked = !!status.gestures_enabled;
        $<HTMLSelectElement>('cv-gestures-level').value = status.gestures_level;
        void refreshPeople().catch(() => { /* an older app without face recognition */ });
        // Voice speed: Studio's slider is the one control; bring the app in line with it.
        const wanted = speedWanted?.();
        if (wanted !== undefined && status.voice_speed !== undefined && Math.abs(status.voice_speed - wanted) > 0.01) {
            void setLiveSpeed(wanted).catch(() => { /* shown when the slider moves */ });
        }
        loaded = true;
        note('q-live-note', '');
    } catch (e) {
        note('q-live-note', `Couldn't read the conversation settings: ${errText(e)}`, true);
    }
}

/** What the form showed when it was last filled in, to tell whether something was typed since. */
let shown = '';
const formNow = () => JSON.stringify(editedPersonality(null));
const unsaved = () => shown !== '' && (formNow() !== shown || editingVoice());

function fillPersonalities(p: AllPersonalities, current: string) {
    const typing = unsaved(); // never overwrite what someone is typing
    const names = p.personalities.map((x) => x.name);
    const sel = $<HTMLSelectElement>('cv-personality');
    const keep = sel.value;
    sel.replaceChildren(...names.map((n) => h('option', {
        value: n, textContent: personalityLabel(n) + (n === p.startup ? ' (starts with)' : ''),
    })));
    sel.value = keep && names.includes(keep) ? keep : current;
    sel.disabled = p.locked;
    const quick = $<HTMLSelectElement>('q-personality');
    const picked = isHeld(quick) && names.includes(quick.value) ? quick.value : current; // a choice that waits for Save stays
    quick.replaceChildren(...names.map((n) => h('option', { value: n, textContent: personalityLabel(n) })));
    quick.value = picked;
    showPicker(names, picked, p.locked);
    $('cv-g-personalities-state').textContent = `Reachy is ${personalityLabel(p.startup)}`;
    tellPersona();
    void loadIcons(p);
    if (!typing || sel.value !== keep) showPersonality(sel.value);
    if (p.locked) note('cv-p-note', `This robot is set to always use ${personalityLabel(p.locked_to ?? '')}.`);
}

// ------------------------------------------------------------------ personality pictures

const icons = new Map<string, string>(); // a personality's name -> its picture (an address an <img> can show)
let chosen = '';
let pickerLocked = false;

function picture(name: string): HTMLElement {
    const src = icons.get(name);
    // Without its picture yet: its first letter.
    return src ? h('img', { src, alt: '', draggable: false }) : h('span', { className: 'letter', textContent: personalityLabel(name)[0] });
}

/** Quick settings: a picture and a name for every personality; yours first. */
function showPicker(names: string[], current: string, locked: boolean) {
    chosen = current;
    pickerLocked = locked;
    const mine = names.filter((n) => n.startsWith('user_personalities/'));
    const order = [...mine, ...names.filter((n) => !mine.includes(n))];
    const had = document.activeElement?.closest('#q-personas') ? (document.activeElement as HTMLElement).dataset.name : null;
    $('q-personas').replaceChildren(...order.map((n) => {
        const on = n === current;
        const b = h('button', { type: 'button', className: on ? 'persona on' : 'persona', disabled: locked && !on, title: personalityLabel(n) },
            picture(n), h('span', { className: 'persona-name', textContent: personalityLabel(n) }));
        b.dataset.name = n;
        b.tabIndex = on ? 0 : -1;
        b.setAttribute('role', 'radio');
        b.setAttribute('aria-checked', String(on));
        b.onclick = () => { if (n !== chosen) pick(n); };
        return b;
    }));
    if (had) $('q-personas').querySelector<HTMLElement>(`[data-name="${CSS.escape(had)}"]`)?.focus();
}

/** Show the choice; like the other quick settings it is used once Save is pressed. */
function pick(name: string) {
    const sel = $<HTMLSelectElement>('q-personality');
    sel.value = name;
    if (all) showPicker(all.personalities.map((x) => x.name), name, pickerLocked);
    sel.dispatchEvent(new Event('change', { bubbles: true }));
}

/** Save was pressed: use it. If that fails, show again what Reachy really uses. */
async function usePicked(): Promise<string> {
    const name = $<HTMLSelectElement>('q-personality').value;
    if (await choosePersonality(name, 'q-personality-note')) return '';
    const problem = $('q-personality-note').textContent || "Reachy didn't answer.";
    note('q-personality-note', '');
    if (all) fillPersonalities(all, all.startup);
    return problem;
}

/** Arrow keys move through the pictures, as in any group of choices; Enter or Space picks. */
function pickerKeys(e: KeyboardEvent) {
    const step = ({ ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 } as Record<string, number>)[e.key];
    if (!step) return;
    e.preventDefault();
    const items = [...$('q-personas').querySelectorAll<HTMLButtonElement>('button:not(:disabled)')];
    const at = items.indexOf(document.activeElement as HTMLButtonElement);
    items[(at + step + items.length) % items.length]?.focus();
}

async function loadIcons(p: AllPersonalities) {
    const id = await robotId();
    if (!id) return;
    const wanted = Object.fromEntries(p.personalities.map((x) => [x.name, x.avatar_id ?? '']));
    const got = await api.personalityIcons(id, { icons: wanted, ...ssh() }).catch(() => null);
    if (!got) return;
    icons.clear();
    for (const [name, svg] of Object.entries(got.icons)) icons.set(name, `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`);
    if (all) showPicker(all.personalities.map((x) => x.name), chosen, pickerLocked);
    tellPersona();
    showPicture($<HTMLSelectElement>('cv-personality').value);
}

/** The picture in the personality form; only your own personalities can have another one. */
function showPicture(name: string) {
    $('cv-p-picture').replaceChildren(name ? picture(name) : '');
    const p = all?.personalities.find((x) => x.name === name);
    const mine = name.startsWith('user_personalities/') && !all?.locked;
    show($('cv-p-picture-choose'), mine);
    show($('cv-p-picture-reset'), mine && !!p && p.avatar_id === name);
}

/** Any picture file as Studio keeps them: 512 by 512, nothing cut off, as a PNG inside an SVG. */
async function asIcon(file: File): Promise<string> {
    const url = URL.createObjectURL(file);
    try {
        const img = new Image();
        img.src = url;
        await img.decode();
        const w = img.naturalWidth || 512;
        const height = img.naturalHeight || 512;
        const scale = 512 / Math.max(w, height);
        const canvas = h('canvas', { width: 512, height: 512 });
        const c = canvas.getContext('2d')!;
        c.imageSmoothingQuality = 'high';
        c.drawImage(img, (512 - w * scale) / 2, (512 - height * scale) / 2, w * scale, height * scale);
        return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><image width="512" height="512" href="${canvas.toDataURL('image/png')}"/></svg>`;
    } finally {
        URL.revokeObjectURL(url);
    }
}

async function savePicture(file: File | null) {
    const name = $<HTMLSelectElement>('cv-personality').value;
    note('cv-p-picture-note', 'Saving…');
    let svg = '';
    try {
        if (file) svg = await asIcon(file);
    } catch {
        note('cv-p-picture-note', "That file isn't a picture Studio can read. Try a PNG, JPG or SVG.", true);
        return;
    }
    try {
        all = await personalityCall('picture', { name, svg });
        await loadIcons(all);
        note('cv-p-picture-note', file ? `${personalityLabel(name)} has a new picture.` : 'Back to the standard picture.');
    } catch (e) {
        note('cv-p-picture-note', errText(e), true);
    }
}

function showPersonality(name: string) {
    showPicture(name);
    note('cv-p-picture-note', '');
    const p = all?.personalities.find((x) => x.name === name);
    const editable = !!p && !all?.locked;
    $<HTMLInputElement>('cv-p-name').value = p ? personalityLabel(p.name) : '';
    $<HTMLInputElement>('cv-p-greeting').value = p?.greeting ?? '';
    $<HTMLInputElement>('cv-p-answers').value = (p?.answers_to ?? []).join(', ');
    if (live()) void showHearing('cv-p-hearing', p?.answers_to ?? []);
    $<HTMLInputElement>('cv-p-answers').disabled = !editable || !name.startsWith('user_personalities/');
    $<HTMLTextAreaElement>('cv-p-instructions').value = p?.instructions ?? '';
    $<HTMLInputElement>('cv-p-voice').value = p && !p.uses_default_voice ? p.voice : '';
    defaultVoice = p?.uses_default_voice ? p.voice : '';
    syncVoicePick();
    const tools = $('cv-p-tools');
    tools.replaceChildren(...(p?.available_tools ?? []).map((t) => h('label', { className: 'tool' },
        h('input', { type: 'checkbox', value: t, checked: p!.enabled_tools.includes(t), disabled: !editable }),
        h('span', { textContent: t.replace(/_/g, ' ') }))));
    for (const id of ['cv-p-save', 'cv-p-use', 'cv-p-delete', 'cv-p-copy']) {
        $<HTMLButtonElement>(id).disabled = !editable;
    }
    // Pollen's own personalities can't be deleted; yours can.
    $<HTMLButtonElement>('cv-p-delete').disabled = !editable || !name.startsWith('user_personalities/');
    shown = formNow();
}

// ------------------------------------------------------------------ people (face recognition)

function seen(seconds: number): string {
    if (!seconds) return '';
    const d = new Date(seconds * 1000);
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function fillPeople(p: People) {
    const box = $('cv-people');
    if (!p.people.length) {
        box.replaceChildren(h('p', { className: 'hint', textContent: p.enabled
            ? 'Nobody yet: Reachy remembers people once it has learned their name.'
            : 'Nobody yet. Turn on "Recognise people" above.' }));
    } else {
        box.replaceChildren(...p.people.map((person) => {
            const name = h('input', { type: 'text', value: person.name, title: 'Name' });
            const details = h('textarea', { rows: Math.max(2, person.details.length), value: person.details.join('\n'),
                title: 'What Reachy remembers about them, one thing per line', placeholder: 'What Reachy remembers about them, one thing per line' });
            const info = h('span', { className: 'hint', textContent:
                `Met ${seen(person.first_seen)}, last seen ${seen(person.last_seen)}, ${person.times_seen} time${person.times_seen === 1 ? '' : 's'}` });
            const save = h('button', { type: 'button', className: 'secondary small', textContent: 'Save',
                onclick: () => void rpc('faces.update', {
                    id: person.id, name: name.value.trim(),
                    details: details.value.split('\n').map((l) => l.trim()).filter(Boolean),
                }).then(() => note('cv-people-note', `Saved ${name.value.trim()}.`), fail('cv-people-note')) });
            const forget = h('button', { type: 'button', className: 'secondary small', textContent: 'Forget',
                onclick: async () => {
                    if (!(await confirmBox(`Forget ${person.name} completely: their faceprints and everything Reachy remembers about them?`, 'Forget'))) return;
                    void rpc('faces.forget', { id: person.id }).then(refreshPeople, fail('cv-people-note'));
                } });
            const extras: HTMLElement[] = [];
            if (person.household !== undefined) {
                const box = h('input', { type: 'checkbox', checked: person.household });
                box.onchange = () => void rpc('faces.update', { id: person.id, household: box.checked })
                    .then(() => note('cv-people-note', `${person.name} ${box.checked ? 'is part of' : 'is no longer part of'} the household.`),
                        (e) => { box.checked = !box.checked; fail('cv-people-note')(e); });
                extras.push(h('label', { className: 'switch' }, box, h('span', {}), ' Part of the household'));
            }
            const kept = [
                ...(person.messages ?? []).map((m) => ({ id: m.id, text: `Message${m.from ? ` from ${m.from}` : ''}: ${m.text}` })),
                ...(person.topics ?? []).map((t) => ({ id: t.id, text: `To ask from ${t.ask_on}: ${t.text}` })),
            ];
            for (const k of kept) {
                extras.push(h('div', { className: 'item' }, h('span', {}, k.text), h('span', { className: 'spacer' }),
                    h('button', { type: 'button', className: 'secondary small', textContent: 'Delete',
                        onclick: () => void rpc('faces.update', { id: person.id, delete: [k.id] }).then(refreshPeople, fail('cv-people-note')) })));
            }
            return h('div', { className: 'person' }, h('div', { className: 'row' }, name, save, forget), ...extras, details, info);
        }));
    }
    const state = !p.enabled ? '' : p.error ? p.error : !p.models_ready ? 'The face models are not on the robot yet: turn the switch off and on again.'
        : p.watching ? 'Watching for faces.' : '';
    note('cv-people-note', state, !!p.error);
}

/** Say which names Reachy can't pick out of the sound well (too short, or too much like ordinary words). */
export function hearingWarning(names: Hearing[]): string {
    const named = (some: Hearing[]) => some.map((n) => `"${n.name}"`).join(' and ');
    const list = (q: string) => named(names.filter((n) => n.quality === q && n.sounds !== ''));
    const poor = list('poor');
    const fair = list('fair');
    const unread = named(names.filter((n) => n.sounds === ''));
    return [
        unread && `${unread}: Reachy can only work out how a name sounds from the letters A to Z, so the antennas will react `
            + 'late. Reachy still answers to it. To help, add how it sounds in English letters under "Also answers to".',
        poor && `${poor}: too short, or too much like ordinary words, to hear while you are talking, so the antennas will `
            + 'mostly react late. Reachy still answers to it. Names of two syllables or more work best.',
        fair && `${fair}: may be missed in a noisy room; the antennas then react a little later.`,
    ].filter(Boolean).join(' ');
}

async function showHearing(id: string, names?: string[]) {
    let text = '';
    try {
        if (!names || names.length) text = hearingWarning((await rpc<{ names: Hearing[] }>('name.hearing', names ? { names } : {})).names);
    } catch { /* an older conversation app can't tell */ }
    $(id).textContent = text;
    show($(id), !!text);
}

/** The sentences Reachy didn't answer for want of its name, each with a one-click "add this spelling". */
async function refreshMissed() {
    void showHearing('cv-name-hearing');
    const box = $('cv-p-missed');
    let got: Ignored;
    try {
        got = await rpc<Ignored>('name.ignored');
    } catch {
        show(box, false);
        return;
    }
    const list = $('cv-p-missed-list');
    const mine = got.personality.startsWith('user_personalities/');
    const rows = got.ignored.slice(0, 6).map((i) => {
        const add = i.suggestion && mine && !got.answers_to.some((a) => a.toLowerCase() === i.suggestion!.toLowerCase())
            ? h('button', { type: 'button', className: 'secondary small', textContent: `Answer to "${i.suggestion}"` })
            : null;
        if (add) add.onclick = () => void addSpelling(got.personality, i.suggestion!);
        return h('li', {}, h('span', { textContent: `“${i.text}” ` }), add ?? '');
    });
    list.replaceChildren(...rows);
    show(box, got.enabled && rows.length > 0);
}

/** Add *spelling* to the names *personality* answers to (saved like any change to it, in Studio's copy). */
async function addSpelling(personality: string, spelling: string) {
    const p = all?.personalities.find((x) => x.name === personality);
    if (!p) { note('cv-p-note', 'Refresh the personalities first.', true); return; }
    note('cv-p-note', `Adding "${spelling}"…`);
    try {
        all = await personalityCall('save', {
            name: personality.replace(/^user_personalities\//, ''), instructions: p.instructions, greeting: p.greeting,
            voice: p.uses_default_voice ? '' : p.voice, answers_to: [...(p.answers_to ?? []), spelling], overwrite: true,
        });
        if (unsaved() && $<HTMLSelectElement>('cv-personality').value === personality) {
            // The form keeps what is being typed: put the new spelling in it too, or saving would drop it.
            const box = $<HTMLInputElement>('cv-p-answers');
            box.value = [box.value.trim().replace(/,$/, ''), spelling].filter(Boolean).join(', ');
        }
        fillPersonalities(all, all.startup);
        note('cv-p-note', `${personalityLabel(personality)} now answers to "${spelling}" too.`);
        void refreshMissed();
    } catch (e) {
        note('cv-p-note', errText(e), true);
    }
}

async function refreshPeople() {
    fillPeople(await rpc<People>('faces.list'));
}

// ------------------------------------------------------------------ actions

function editedPersonality(asNew: string | null) {
    const tools = [...document.querySelectorAll<HTMLInputElement>('#cv-p-tools input:checked')].map((i) => i.value);
    const current = $<HTMLSelectElement>('cv-personality').value;
    return {
        name: asNew ?? current.replace(/^user_personalities\//, ''),
        instructions: $<HTMLTextAreaElement>('cv-p-instructions').value,
        greeting: $<HTMLInputElement>('cv-p-greeting').value,
        answers_to: $<HTMLInputElement>('cv-p-answers').value,
        voice: $<HTMLInputElement>('cv-p-voice').value.trim(),
        tools_text: tools.map((t) => `${t}\n`).join(''),
        overwrite: asNew === null,
    };
}

async function savePersonality(asNew: string | null) {
    const body = editedPersonality(asNew);
    if (!body.instructions.trim()) { note('cv-p-note', 'The instructions can’t be empty.', true); return; }
    note('cv-p-note', 'Saving…');
    const sent = formNow();
    try {
        all = await personalityCall('save', body);
        const saved = all.done?.value ?? body.name;
        const more = formNow() !== sent; // typed while it was saving: keep it
        fillPersonalities(all, all.startup);
        if (more) {
            note('cv-p-note', `Saved ${personalityLabel(saved)} as it was when you pressed Save. What you typed since is not saved yet.`);
            return;
        }
        $<HTMLSelectElement>('cv-personality').value = saved;
        showPersonality(saved);
        note('cv-p-note', saved === all.startup && live()
            ? `Saved ${personalityLabel(saved)}. Press "Use this one" to hear the changes now.`
            : `Saved ${personalityLabel(saved)}.`);
    } catch (e) {
        note('cv-p-note', errText(e), true);
    }
}

/** Typed in the chat while Reachy talks on its own: it says it (in its own words and voice). */
let speedWanted: (() => number) | null = null;

/** Studio's voice speed, so a conversation app that starts later can be brought in line. */
export function followVoiceSpeed(get: () => number) { speedWanted = get; }

/** Send a voice speed to the conversation app, if it is running. Returns its answer, or null if it isn't running. */
export async function setLiveSpeed(speed: number): Promise<string | null> {
    if (!live()) return null;
    try {
        const r = await rpc<{ speed: number; status?: string }>('voice.set_speed', { speed });
        return r.status ?? `Voice speed ${r.speed}×.`;
    } catch (e) {
        const text = errText(e);
        if (/method not found|unknown method|-32601/i.test(text)) {
            throw new Error('The conversation app on the robot is too old for voice speed: update it (Settings, Conversation app).');
        }
        throw e;
    }
}

export async function sayToReachy(text: string) {
    if (!text.trim()) return;
    addMessage('user', text);
    try {
        await rpc('conversation.say', { text });
    } catch (e) {
        addMessage('error', `Reachy couldn't take that: ${errText(e)}`);
    }
}

// ------------------------------------------------------------------ transcript in the chat

const partial: Record<string, HTMLElement | null> = { user: null, assistant: null };

function onTranscript(p: Record<string, unknown>) {
    if (!$<HTMLInputElement>('opt-transcript').checked) return;
    const role = p.role === 'assistant' ? 'assistant' : 'user';
    // [feeling] tags are for the body, never shown.
    const text = parseTags(String(p.text ?? ''), new Map()).text;
    if (!text) return;
    let el = partial[role];
    if (!el) {
        el = addMessage(role, text);
        el.classList.add('heard');
        el.title = role === 'user' ? 'What Reachy heard' : 'What Reachy said';
    } else {
        el.textContent = text;
    }
    partial[role] = p.final ? null : el;
    if (p.final) el.classList.remove('partial'); else el.classList.add('partial');
}

// ------------------------------------------------------------------ wiring

// ------------------------------------------------------------------ personality voice dropdown

const CUSTOM = '\u0000custom';
let voiceChoices: string[] = [];
let defaultVoice = '';

/** Whether a custom voice is being entered: "A mix or another name…" was picked, or its box is in use. */
function editingVoice(): boolean {
    const box = $<HTMLInputElement>('cv-p-voice');
    if ($<HTMLSelectElement>('cv-p-voice-pick').value !== CUSTOM) return false;
    const value = box.value.trim();
    return document.activeElement === box || value === '' || voiceChoices.includes(value)
        || (shown !== '' && formNow() !== shown);
}

/** Fill the voice dropdown (the default, the voice server's voices, a mix) to match the voice box.
 *  With *editing*, the box is being typed in: it stays as it is. */
function syncVoicePick(editing = false) {
    const pick = $<HTMLSelectElement>('cv-p-voice-pick');
    const box = $<HTMLInputElement>('cv-p-voice');
    const value = box.value.trim();
    pick.replaceChildren(
        h('option', { value: '', textContent: defaultVoice ? `The default (${defaultVoice})` : 'The default' }),
        ...voiceChoices.map((v) => h('option', { value: v, textContent: v })),
        h('option', { value: CUSTOM, textContent: 'A mix or another name…' }),
    );
    const listed = !editing && (value === '' || voiceChoices.includes(value));
    pick.value = listed ? value : CUSTOM;
    show(box, !listed);
}

export function initConversationLive(opts: { addMessage: AddMessage }) {
    $<HTMLSelectElement>('cv-p-voice-pick').onchange = () => {
        const pick = $<HTMLSelectElement>('cv-p-voice-pick');
        const box = $<HTMLInputElement>('cv-p-voice');
        if (pick.value === CUSTOM) {
            show(box, true);
            box.focus();
        } else {
            box.value = pick.value;
            show(box, false);
        }
    };
    $('cv-people-refresh').onclick = () => void refreshPeople().catch(fail('cv-people-note'));
    $('cv-people-forget-all').onclick = async () => {
        if (!(await confirmBox('Forget everyone Reachy knows? Their faceprints and what it remembered about them are deleted.', 'Forget everyone'))) return;
        void rpc('faces.forget', { all: true }).then(refreshPeople, fail('cv-people-note'));
    };
    addMessage = opts.addMessage;

    // Quick settings
    for (const [q, cv, method] of [['q-camera', 'cv-camera', 'vision.set']] as const) {
        const set = (from: string, other: string) => () => {
            const enabled = $<HTMLInputElement>(from).checked;
            $<HTMLInputElement>(other).checked = enabled;
            saving(rpc(method, { enabled }).then(() => { keep(); return ''; }, (e) => {
                $<HTMLInputElement>(from).checked = $<HTMLInputElement>(other).checked = !enabled;
                if (!from.startsWith('q')) fail('cv-live-note')(e);
                return errText(e);
            }));
        };
        $(q).onchange = set(q, cv);
        $(cv).onchange = set(cv, q);
    }
    $('cv-language').onchange = () => {
        const language = $<HTMLSelectElement>('cv-language').value;
        void rpc<{ message?: string }>('language.set', { language, scope: 'all' })
            .then((r) => { note('cv-live-note', r.message ?? ''); keep(); }, fail('cv-live-note'));
    };
    const transcript = $<HTMLInputElement>('opt-transcript');
    transcript.checked = store.get('transcript') !== '0';
    transcript.onchange = () => saving(store.set('transcript', transcript.checked ? '1' : '0'));

    // Settings → Conversation app
    $('cv-personality').onchange = () => showPersonality($<HTMLSelectElement>('cv-personality').value);
    /** Show on the pressed button that it is busy until *work* ends. */
    const busy = (id: string, work: Promise<unknown>) => void work.finally(working($(id)));
    $('cv-p-use').onclick = () => busy('cv-p-use', choosePersonality($<HTMLSelectElement>('cv-personality').value, 'cv-p-note'));
    $('cv-p-refresh').onclick = () => {
        note('cv-p-note', unsaved() ? 'Your unsaved changes were kept. Choose another personality and come back to drop them.' : '');
        const done = working($('cv-p-refresh'));
        void loadPersonalities().finally(done);
        if (live()) void refreshMissed();
    };
    $('q-personas').onkeydown = pickerKeys;
    $('q-personality').onchange = () => saving(usePicked());
    const file = $<HTMLInputElement>('cv-p-picture-file');
    $('cv-p-picture-choose').onclick = () => file.click();
    file.onchange = () => {
        const chosenFile = file.files?.[0];
        file.value = '';
        if (chosenFile) busy('cv-p-picture-choose', savePicture(chosenFile));
    };
    $('cv-p-picture-reset').onclick = () => busy('cv-p-picture-reset', savePicture(null));
    $('cv-p-answers').onchange = () => {
        const typed = $<HTMLInputElement>('cv-p-answers').value.split(',').map((n) => n.trim()).filter(Boolean);
        if (live()) void showHearing('cv-p-hearing', typed);
    };
    $('cv-p-save').onclick = () => busy('cv-p-save', savePersonality(null));
    $('cv-p-copy').onclick = () => {
        const name = $<HTMLInputElement>('cv-p-newname').value.trim();
        if (!name) { note('cv-p-note', 'Give the new personality a name first.', true); return; }
        busy('cv-p-copy', savePersonality(name));
    };
    $('cv-p-delete').onclick = async () => {
        const name = $<HTMLSelectElement>('cv-personality').value;
        const done = working($('cv-p-delete'));
        try {
            all = await personalityCall('delete', { name });
            shown = ''; // its unsaved changes go with it
            fillPersonalities(all, all.startup);
            note('cv-p-note', `${personalityLabel(name)} deleted.`);
        } catch (e) {
            note('cv-p-note', errText(e), true);
        } finally {
            done();
        }
    };
    $('cv-gestures').onchange = () => void rpc('gestures.set_enabled', { enabled: $<HTMLInputElement>('cv-gestures').checked })
        .then(keep, fail('cv-live-note'));
    $('cv-gestures-level').onchange = () => void rpc('gestures.set_level', { level: $<HTMLSelectElement>('cv-gestures-level').value })
        .then(keep, fail('cv-live-note'));

    onNote('conversation.transcript', onTranscript);
    onNote('conversation.personality', () => { if (loaded) void loadAll(); });
    on(ROBOTS_CHANGED, () => void loadPersonalities());
    onLink((up) => { if (up && live()) void loadAll(); else if (!up) setAvailable(false); });
    window.addEventListener('studio:talking', () => void loadAll());
    window.addEventListener('studio:tab', (e) => {
        const tab = (e as CustomEvent<string>).detail;
        if ((tab === 'quick' || tab === 'conversation') && !loaded) void loadAll();
        if ((tab === 'quick' || tab === 'conversation') && !all) void loadPersonalities();
    });
    setAvailable(false);
    void loadPersonalities();
}
