/** Weather place: country + postal code or town, looked up once (Open-Meteo) and confirmed by the user. */

import { api, type Place } from './api.js';
import { $, errText, h } from './ui.js';

const WEATHER = 'https://api.open-meteo.com';
const PLACES = 'https://geocoding-api.open-meteo.com';

// ISO 3166-1 alpha-2 codes; the names come from the browser, in the user's language.
const CODES = 'AD AE AF AG AI AL AM AO AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BW BY BZ CA CC CD CF '
    + 'CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH '
    + 'GI GL GM GN GP GQ GR GT GU GW GY HK HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ '
    + 'LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL '
    + 'NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR '
    + 'SS ST SV SX SY SZ TC TD TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS XK YE YT ZA ZM ZW';

const input = (id: string) => $<HTMLInputElement>(id);

/** The region of the browser's language ("en-US" -> "US"): only a first guess, never sent anywhere. */
function likelyCountry(): string {
    for (const l of navigator.languages ?? [navigator.language]) {
        const region = /-([A-Z]{2})\b/.exec(l)?.[1];
        if (region) return region;
    }
    return 'US';
}

/** Show the place in use, after the settings were loaded or changed. */
export function showWeather() {
    const where = input('cv-weatherLocation').value.trim();
    const name = input('cv-weatherPlace').value.trim();
    $('wx-now').textContent = where ? `Weather for ${name || where}.` : 'No place yet: Reachy has no weather.';
    $<HTMLButtonElement>('wx-clear').disabled = !where;
    input('wx-elsewhere').checked = !!input('cv-weatherGeocodingUrl').value.trim();
}

function pick(p: Place) {
    input('cv-weatherLocation').value = p.location;
    input('cv-weatherPlace').value = p.name;
    if (!input('cv-weatherUrl').value.trim()) input('cv-weatherUrl').value = WEATHER;
    $('wx-list').replaceChildren();
    showWeather();
    $('wx-note').textContent = `Chosen: ${p.label}. Press "Save on the robot" at the bottom to use it.`;
}

async function find() {
    const note = $('wx-note');
    const list = $('wx-list');
    const button = $<HTMLButtonElement>('wx-find');
    list.replaceChildren();
    note.textContent = 'Looking it up…';
    button.disabled = true;
    try {
        const { places } = await api.places($<HTMLSelectElement>('wx-country').value, input('wx-query').value.trim());
        note.textContent = places.length ? 'Is this it? Click it to choose it.'
            : "Nothing found. Open-Meteo doesn't know every country's postal codes: type the town instead.";
        for (const p of places) {
            const item = h('button', { type: 'button', className: 'item' }, h('strong', {}, p.label));
            item.onclick = () => pick(p);
            list.append(item);
        }
    } catch (e) {
        note.textContent = errText(e);
    } finally {
        button.disabled = false;
    }
}

export function initWeather() {
    const names = new Intl.DisplayNames(undefined, { type: 'region' });
    const select = $<HTMLSelectElement>('wx-country');
    CODES.split(' ').map((c) => ({ c, name: names.of(c) ?? c })).sort((a, b) => a.name.localeCompare(b.name))
        .forEach(({ c, name }) => select.add(new Option(name, c)));
    select.value = likelyCountry();
    $('wx-find').onclick = () => void find();
    input('wx-query').onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); void find(); } };
    $('wx-clear').onclick = () => {
        for (const id of ['cv-weatherLocation', 'cv-weatherPlace', 'cv-weatherUrl', 'cv-weatherGeocodingUrl']) input(id).value = '';
        $('wx-list').replaceChildren();
        showWeather();
        $('wx-note').textContent = 'Press "Save on the robot" at the bottom to turn it off.';
    };
    input('wx-elsewhere').onchange = () => { input('cv-weatherGeocodingUrl').value = input('wx-elsewhere').checked ? PLACES : ''; };
    for (const id of ['cv-weatherLocation', 'cv-weatherPlace', 'cv-weatherGeocodingUrl']) input(id).oninput = showWeather;
    showWeather();
}

/** Coordinates typed by hand need a weather server too: the public one, unless another was given. */
export function completeWeather() {
    if (input('cv-weatherLocation').value.trim() && !input('cv-weatherUrl').value.trim()) input('cv-weatherUrl').value = WEATHER;
}
