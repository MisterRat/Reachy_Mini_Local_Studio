// The live link to the robot (the SDK's video connection), shared with the parts of
// Studio that talk to apps running on the robot: JSON-RPC calls and notifications
// go over its data channel, with the robot's access token, through the robot software.

import type { ReachyMini } from '@pollen-robotics/reachy-mini-sdk';

type Listener = (params: Record<string, unknown>) => void;

let robot: ReachyMini | null = null;
let unhooks: Array<() => void> = [];
const listeners = new Map<string, Set<Listener>>();
const linkWatchers = new Set<(up: boolean) => void>();

function hook() {
    unhooks.forEach((u) => u());
    unhooks = [];
    if (!robot) return;
    for (const [method, set] of listeners) {
        unhooks.push(robot.onNotification(method, (p) => set.forEach((cb) => cb(p))));
    }
}

/** main.ts: the robot connection changed (null when disconnected). */
export function setLink(r: ReachyMini | null) {
    robot = r;
    hook();
    linkWatchers.forEach((cb) => cb(!!r));
}

export const linked = () => robot !== null;

/** Call a JSON-RPC method on the robot or its running app (e.g. `personalities.list`). */
export async function rpc<T = unknown>(method: string, params: Record<string, unknown> = {}, timeoutMs = 20000): Promise<T> {
    if (!robot) throw new Error('Studio is not connected to the robot right now.');
    return robot.rpcCall<T>(method, params, { timeoutMs });
}

/** Listen to a notification the app pushes (e.g. `conversation.transcript`), across reconnects. */
export function onNote(method: string, cb: Listener): () => void {
    let set = listeners.get(method);
    if (!set) { set = new Set(); listeners.set(method, set); }
    set.add(cb);
    hook();
    return () => { listeners.get(method)?.delete(cb); };
}

export function onLink(cb: (up: boolean) => void) { linkWatchers.add(cb); }
