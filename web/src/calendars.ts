/** The calendars Reachy may read (secret links, kept in Studio's credential store), and checks of these and the news. */

import { api, type Calendar } from './api.js';
import { rpc } from './link.js';
import { $, confirmBox, errText, h } from './ui.js';

const input = (id: string) => $<HTMLInputElement>(id);

function note(id: string, text: string, error = false) {
    $(id).textContent = text;
    $(id).className = error ? 'error' : 'hint';
}

/** *send* puts the links on the robot; it returns what went wrong, or nothing. */
export function initCalendars(send: () => Promise<string>) {
    const say = (text: string, error = false) => note('cal-note', text, error);

    function render(list: Calendar[]) {
        $('cal-list').replaceChildren(...list.map((c) => {
            const remove = h('button', { type: 'button', className: 'secondary small', title: `Remove ${c.name}` }, 'Remove');
            remove.onclick = async () => {
                if (await confirmBox(`Remove the calendar "${c.name}"? Reachy can't read it any more. The calendar itself isn't changed.`, 'Remove')) {
                    await change({ remove: c.id }, 'Removed.');
                }
            };
            return h('div', { className: 'item' }, h('strong', {}, c.name), h('span', { className: 'hint' }, ` ${c.host}`),
                h('span', { className: 'spacer' }), remove);
        }));
    }

    async function change(what: Parameters<typeof api.calendars>[0], done: string) {
        try {
            render((await api.calendars(what)).calendars);
        } catch (e) {
            say(errText(e), true);
            return;
        }
        input('cal-name').value = '';
        input('cal-url').value = '';
        say('Saving on the robot…');
        const problem = await send();
        say(problem || done, !!problem);
    }

    $('cal-add').onclick = () => {
        if (!input('cal-url').value.trim()) { say("Paste the calendar's link first.", true); return; }
        void change({ name: input('cal-name').value.trim(), url: input('cal-url').value.trim() }, 'Added. Press Check to see if Reachy can read it.');
    };
    $('cal-check').onclick = async () => {
        say('Reachy is reading…');
        try {
            const r = await rpc<{ calendars: number; events: number; problems: string[] }>('calendar.check', {}, 40000);
            if (r.problems.length) say(`Not everything could be read. ${r.problems.join('. ')}.`, true);
            else say(r.calendars ? `Works: ${r.events} event${r.events === 1 ? '' : 's'} in the next 30 days.` : 'No calendar on the robot yet.');
        } catch (e) { say(`Only while Reachy talks on its own: ${errText(e)}`, true); }
    };
    $('news-check').onclick = async () => {
        note('news-note', 'Reachy is reading…');
        try {
            const r = await rpc<{ feeds: number; stories: number; problems: string[] }>('news.check', {}, 40000);
            if (r.problems.length) note('news-note', `Not everything could be read. ${r.problems.join('. ')}.`, true);
            else note('news-note', r.feeds ? `Works: ${r.stories} headlines.` : 'No news sources saved on the robot yet.');
        } catch (e) { note('news-note', `Only while Reachy talks on its own: ${errText(e)}`, true); }
    };
    void api.calendars().then((r) => render(r.calendars), () => {});
}
