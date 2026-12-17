// Expressions: the robot's recorded moves grouped by feeling, and [bracket] tags in the AI's replies.
//
// Pollen's libraries have several takes of most feelings ("relief1", "relief2"). Studio shows one
// "Relief" and plays a random take each time. Dances and other moves that aren't feelings are
// idle moves instead (Settings, Robots, Idle behaviours). The AI shows feelings by writing a word in
// [brackets] ("[relief] That was close!"): Reachy acts it out, and the tag is never shown or
// spoken. Any bracket tag is removed from what is shown and spoken, matched or not.

/** "relief2" → "relief", "dance_groove_1" → "dance_groove". */
export function groupKey(name: string): string {
    return name.toLowerCase().replace(/[_-]?\d+$/, '');
}

/** "surprised" → "Surprised", "hip_hop" → "Hip hop". */
export function groupLabel(key: string): string {
    const words = key.replace(/[_-]+/g, ' ').trim();
    return words.charAt(0).toUpperCase() + words.slice(1);
}

/**
 * Moves of the emotions library that aren't feelings. Dances, waiting and knocking are
 * idle moves (the robot plays them now and then while idle); waking and sleeping
 * belong to Wake up and Sleep; writing an NFC tag and switching personality belong to the
 * conversation app. None of them are offered as expressions.
 */
export const NOT_FEELINGS = new Set(['dance', 'waiting', 'toc-toc-toc', 'mini-deep-sleep', 'wake-mini-up',
    'write-tag', 'switch-personality']);

/** Feelings grouped: key → every take of it, in a stable order (non-feelings left out). */
export function groupMoves(names: string[]): Map<string, string[]> {
    const groups = new Map<string, string[]>();
    for (const name of [...names].sort()) {
        const key = groupKey(name);
        if (!key || NOT_FEELINGS.has(key)) continue;
        const list = groups.get(key) ?? [];
        list.push(name);
        groups.set(key, list);
    }
    return new Map([...groups.entries()].sort(([a], [b]) => a.localeCompare(b)));
}

/** One take of a feeling, chosen at random. */
export function pickTake(takes: string[], random: () => number = Math.random): string | undefined {
    return takes.length ? takes[Math.floor(random() * takes.length) % takes.length] : undefined;
}

/**
 * Words a model uses for feelings, and the library's names for them (first that exists wins).
 * Models rarely stick to the list in the prompt, so common variants are accepted too.
 */
const ALIASES: Record<string, string[]> = {
    happy: ['cheerful', 'happy', 'enthusiastic', 'laughing'], joy: ['cheerful', 'happy'], glad: ['cheerful', 'happy'],
    smile: ['cheerful', 'happy'], smiling: ['cheerful', 'happy'], cheerful: ['cheerful', 'happy'],
    excited: ['enthusiastic', 'cheerful', 'amazed'], thrilled: ['enthusiastic', 'amazed'], eager: ['enthusiastic'],
    laugh: ['laughing'], laughs: ['laughing'], giggle: ['laughing'], haha: ['laughing'], funny: ['laughing'],
    love: ['loving', 'grateful'], loving: ['loving', 'grateful'], affectionate: ['loving'], thanks: ['grateful'], thankful: ['grateful'],
    proud: ['proud', 'success'], success: ['success', 'proud'], win: ['success', 'proud'],
    sad: ['sad', 'downcast', 'lonely', 'resigned'], unhappy: ['sad', 'downcast'], upset: ['sad', 'downcast'],
    disappointed: ['disappointed', 'downcast', 'sad'], lonely: ['lonely', 'sad'], sorry: ['sorry', 'downcast', 'sad'],
    crying: ['sad', 'downcast'], cry: ['sad', 'downcast'],
    angry: ['furious', 'rage', 'frustrated', 'irritated'], mad: ['furious', 'rage'], annoyed: ['irritated', 'frustrated'],
    frustrated: ['frustrated', 'irritated'], grumpy: ['irritated', 'frustrated'],
    surprised: ['amazed', 'surprised', 'oops'], surprise: ['amazed', 'surprised'], shocked: ['amazed', 'surprised'], wow: ['amazed'],
    oops: ['oops', 'uncomfortable'],
    scared: ['fear', 'scared', 'anxiety'], afraid: ['fear', 'scared'], fear: ['fear', 'scared'],
    worried: ['anxiety', 'fear'], anxious: ['anxiety', 'fear'], nervous: ['anxiety', 'shy'],
    thinking: ['thoughtful', 'curious', 'inquiring', 'attentive'], think: ['thoughtful', 'curious'], hmm: ['thoughtful', 'curious'],
    curious: ['curious', 'inquiring'], wondering: ['curious', 'inquiring'], listening: ['attentive'], attentive: ['attentive'],
    confused: ['confused', 'uncertain', 'lost'], puzzled: ['confused', 'uncertain'], unsure: ['uncertain', 'confused'],
    tired: ['tired', 'exhausted', 'boredom', 'sleep'], sleepy: ['sleep', 'tired'], bored: ['boredom', 'tired'], exhausted: ['exhausted', 'tired'],
    relieved: ['relief'], relief: ['relief'], phew: ['relief'],
    embarrassed: ['shy', 'embarrassed', 'uncomfortable'], shy: ['shy'], blush: ['shy'],
    disgusted: ['disgusted'], gross: ['disgusted'],
    yes: ['yes'], agree: ['yes'], nod: ['yes'], no: ['no'], disagree: ['no'],
    hello: ['welcoming', 'hello'], hi: ['welcoming', 'hello'], welcome: ['welcoming'], greeting: ['welcoming'],
    calm: ['serenity', 'calm'], serene: ['serenity'], peaceful: ['serenity'],
};

/** A bracket group up to 60 characters on one line; a Markdown link "[text](url)" is left alone. */
const TAG_GROUP = /\[([^[\]\n]{1,60})\](?!\()/g;
/** Notices Studio writes itself, e.g. "[Model error] …": never stripped. */
const APP_NOTICE = /^\s*\[(?:[^\]]*\b(?:error|warning)\b[^\]]*)\]/i;

/** The library feeling a word means, or null. */
export function feelingFor(word: string, groups: Map<string, string[]>): string | null {
    const w = word.toLowerCase().trim().replace(/[\s-]+/g, '_');
    if (!w) return null;
    if (groups.has(w)) return w;
    for (const candidate of ALIASES[w] ?? []) if (groups.has(candidate)) return candidate;
    // "anxious" ~ "anxiety", "frustrating" ~ "frustrated": same first five letters.
    if (w.length >= 5) {
        for (const key of groups.keys()) if (key.length >= 5 && key.slice(0, 5) === w.slice(0, 5)) return key;
    }
    return null;
}

export interface Tagged {
    /** What is shown and spoken: every [tag] removed. */
    text: string;
    /** Feelings to act out, in order (library keys). */
    feelings: string[];
}

export function parseTags(raw: string, groups: Map<string, string[]>): Tagged {
    if (!raw) return { text: '', feelings: [] };
    if (APP_NOTICE.test(raw)) return { text: raw.trim(), feelings: [] };
    const feelings: string[] = [];
    for (const m of raw.matchAll(TAG_GROUP)) {
        const inner = (m[1] ?? '').toLowerCase().replace(/^(emotion|feeling|mood)\s*:\s*/, '');
        const words = [inner.trim(), ...inner.split(/[^a-z_]+/).filter(Boolean)];
        for (const word of words) {
            const f = feelingFor(word, groups);
            if (f && !feelings.includes(f)) { feelings.push(f); break; }
        }
    }
    const text = raw
        .replace(TAG_GROUP, ' ')
        .replace(/[ \t]{2,}/g, ' ')
        .replace(/ +([,.!?;:])/g, '$1')
        .split('\n').map((l) => l.trim()).join('\n')
        .trim();
    return { text, feelings };
}

/** For the AI's instructions: how to show feelings, with the words this robot can act out. */
export function tagInstructions(groups: Map<string, string[]>): string {
    if (!groups.size) return '';
    const words = [...groups.keys()].map((k) => `[${k}]`).join(', ');
    return `\n\nShow your feelings with your body: put one of these words in square brackets where the feeling `
        + `comes, usually at the start, e.g. "[cheerful] Hello!" or "[thoughtful] Let me see… [relief] Found it.". `
        + 'Your body acts it out; the bracketed word is never shown or spoken, so never explain it. '
        + `Feelings you can act out: ${words}.`;
}
