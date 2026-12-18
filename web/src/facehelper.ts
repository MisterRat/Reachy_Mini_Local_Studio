// While Studio runs, it does the robot's face recognition work on this computer:
// every 3 seconds it asks the conversation app for a photo, finds and fingerprints
// the faces here, and sends back only what it found. The robot then just takes the
// photo. If Studio closes, the app notices and goes back to doing it itself.

import { api } from './api.js';
import { linked, onLink, rpc } from './link.js';

const EVERY_MS = 3000;
const IDLE_MS = 15000; // the app isn't watching for faces: look again later

let timer: number | undefined;

function b64ToBlob(b64: string): Blob {
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    return new Blob([bytes], { type: 'image/jpeg' });
}

async function once(): Promise<number> {
    if (!linked()) return IDLE_MS;
    let photo: { jpeg: string };
    try {
        photo = await rpc<{ jpeg: string }>('faces.photo', {}, 8000);
    } catch {
        return IDLE_MS; // face recognition off, no conversation, or an older app
    }
    try {
        const found = await api.analyzeFaces(b64ToBlob(photo.jpeg));
        await rpc('faces.seen', { faces: found.faces }, 8000);
    } catch {
        return IDLE_MS; // the robot does it itself until Studio can again
    }
    return EVERY_MS;
}

function schedule(ms: number) {
    window.clearTimeout(timer);
    timer = window.setTimeout(() => {
        void once().then(schedule, () => schedule(IDLE_MS));
    }, ms);
}

export function initFaceHelper() {
    onLink((up) => schedule(up ? 1000 : IDLE_MS));
    schedule(IDLE_MS);
}
