/**
 * What only works on the home network, while Reachy is reached through the relay.
 *
 * Installing, backups, Wi-Fi and most settings go over SSH, and the relay doesn't carry
 * that. Parts of the page marked `data-lan` are greyed out then, with the reason in front:
 * `data-lan="active"` for the robot Studio controls, `data-lan="selected"` for the one chosen on
 * the Robots page. `data-lan-values`: also says that the settings shown aren't the robot's.
 * `data-lan-quiet`: greyed out without a reason of its own (it stands next to it).
 *
 * A disabled <fieldset> does it: whatever the rest of Studio enables inside stays off.
 */

import { goto, h, show } from './ui.js';

/** The same, short, for a button's tooltip. */
export const HOME_ONLY = 'On your home network only';

type Scope = 'active' | 'selected';
const state: Record<Scope, 'home' | 'away' | 'relay'> = { active: 'home', selected: 'home' };

/** Is this robot reached through the relay, so without SSH? */
export const viaRelay = (scope: Scope = 'active') => state[scope] !== 'home';

/** Why, in a sentence. *what*: what doesn't work now. */
export function lanReason(scope: Scope = 'active', what = 'This part works'): Array<Node | string> {
    const said = `${what} on your home network only. Reachy is connected through your relay now.`;
    return state[scope] === 'relay'
        ? [`${said} At home, set `, goto('its address', 'robots#rd-address'), ' to reach it directly.']
        : [`${said} Back home? Press Connect on the Reachy tab.`];
}

/** *relayOnly*: saved with the relay as its only way, so it stays that way at home too. */
export function setLan(scope: Scope, relay: boolean, relayOnly: boolean): void {
    state[scope] = !relay ? 'home' : relayOnly ? 'relay' : 'away';
    for (const part of document.querySelectorAll<HTMLElement>(`[data-lan="${scope}"]`)) {
        const set = part.querySelector<HTMLFieldSetElement>(':scope > fieldset.lan');
        if (set) set.disabled = relay;
        const why = part.querySelector<HTMLElement>(':scope > .lan-why');
        if (!why) { part.title = relay ? HOME_ONLY : ''; continue; }
        const values = 'lanValues' in part.dataset ? [" What it shows isn't read from Reachy."] : [];
        why.replaceChildren(...(relay ? [...lanReason(scope), ...values] : []));
        show(why, relay);
    }
}

export function initLan(): void {
    for (const part of document.querySelectorAll<HTMLElement>('[data-lan]')) {
        // The heading (or a folded part's line) stays as it is, above the reason.
        const first = part.firstElementChild;
        const heading = first?.matches('summary, h2, h3') ? first : null;
        const set = h('fieldset', { className: 'lan' });
        set.append(...[...part.childNodes].filter((n) => n !== heading));
        if ('lanQuiet' in part.dataset) part.append(set);
        else part.append(h('p', { className: 'hint why lan-why hidden' }), set);
    }
}
