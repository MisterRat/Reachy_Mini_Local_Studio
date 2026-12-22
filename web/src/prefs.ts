/**
 * The choices made in the Studio window (Quick settings switches, theme, layout,
 * chat model…), kept in Studio's settings file with the other settings.
 *
 * The window's browser storage keeps only a copy, so the page can draw itself the
 * way it was before the settings arrive; deleting the browser data loses nothing.
 */

import { api } from './api.js';

const local = (k: string) => `studio.${k}`;
let saved: Record<string, string> | null = null; // from the settings file, once loaded

export const prefs = {
    get(k: string): string | null {
        if (saved) return saved[k] ?? null;
        try { return localStorage.getItem(local(k)); } catch { return null; }
    },
    set(k: string, v: string): void {
        if (saved) saved[k] = v;
        try { localStorage.setItem(local(k), v); } catch { /* the copy is optional */ }
        void api.saveView({ [k]: v }).catch(() => { /* kept locally; saved with the next change */ });
    },
};

/** Load the saved choices (call before anything reads them). */
export async function loadPrefs(): Promise<void> {
    let got: Record<string, string>;
    try {
        got = (await api.view()).view;
    } catch {
        return; // keep using the window's copy
    }
    if (!Object.keys(got).length) {
        // First start with this: bring over what the window remembered until now.
        const old: Record<string, string> = {};
        try {
            for (let i = 0; i < localStorage.length; i++) {
                const key = localStorage.key(i);
                if (key?.startsWith('studio.')) old[key.slice(7)] = localStorage.getItem(key) ?? '';
            }
        } catch { /* nothing to bring */ }
        if (Object.keys(old).length) got = await api.saveView(old).then((r) => r.view).catch(() => old);
    }
    saved = got;
    try { for (const [k, v] of Object.entries(got)) localStorage.setItem(local(k), v); } catch { /* optional */ }
}
