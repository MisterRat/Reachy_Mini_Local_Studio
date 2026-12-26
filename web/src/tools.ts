/**
 * Tools the language model can call. They run here in the browser, on the
 * robot's WebRTC data channel (no round trip through the server).
 */
import type { ReachyMini } from '@pollen-robotics/reachy-mini-sdk';
import { degToRad, matrixToRpy, radToDeg, rpyToMatrix } from '@pollen-robotics/reachy-mini-sdk';

import type { ToolSpec } from './api.js';

import { feelingFor, groupMoves, pickTake } from './expressions.js';

export const EMOTIONS_DATASET = 'pollen-robotics/reachy-mini-emotions-library';

export interface ToolContext {
    robot: ReachyMini;
    /** Grab a JPEG data URL of the current camera frame, or null. */
    snapshot: () => string | null;
    /** Move names available in the emotions library (may be empty). */
    emotions: () => string[];
    /** Whether the AI model in use takes pictures. */
    canSee?: () => boolean;
    /** Extra instructions for the AI (how to show feelings with [brackets]). */
    promptExtra?: () => string;
}

/** Result handed back to the model; `image` (a data URL) is attached as a follow-up user message. */
export interface ToolResult {
    text: string;
    image?: string;
}

const LIMITS = { roll: 30, pitch: 30, yaw: 60, body: 160, antenna: 180 } as const;
const clamp = (v: unknown, lim: number, fallback = 0): number => {
    const n = Number(v);
    if (!Number.isFinite(n)) return fallback;
    return Math.max(-lim, Math.min(lim, n));
};
const duration = (v: unknown): number => {
    const n = Number(v);
    return Number.isFinite(n) && n > 0 ? Math.min(n, 10) : 1;
};
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function currentPose(robot: ReachyMini) {
    const s = robot.robotState;
    const rpy = Array.isArray(s.head) && s.head.length === 16 ? matrixToRpy(s.head) : null;
    return {
        head_deg: rpy ? { roll: round(rpy.roll), pitch: round(rpy.pitch), yaw: round(rpy.yaw) } : null,
        antennas_deg: Array.isArray(s.antennas)
            ? { right: round(radToDeg(s.antennas[0]!)), left: round(radToDeg(s.antennas[1]!)) } : null,
        body_yaw_deg: typeof s.body_yaw === 'number' ? round(radToDeg(s.body_yaw)) : null,
        motors: s.motor_mode ?? null,
    };
}
const round = (n: number) => Math.round(n * 10) / 10;

export function toolSpecs(ctx: ToolContext): ToolSpec[] {
    const emotions = [...groupMoves(ctx.emotions()).keys()];
    const specs: ToolSpec[] = [
        {
            type: 'function',
            function: {
                name: 'move_head',
                description: 'Move your head smoothly. Angles in degrees: roll tilts sideways (positive = tilt right), '
                    + 'pitch nods (positive = look down), yaw turns (positive = look left). '
                    + `Limits: roll ±${LIMITS.roll}, pitch ±${LIMITS.pitch}, yaw ±${LIMITS.yaw}. `
                    + 'Use 0,0,0 to look straight ahead.',
                parameters: {
                    type: 'object',
                    properties: {
                        roll: { type: 'number' }, pitch: { type: 'number' }, yaw: { type: 'number' },
                        duration: { type: 'number', description: 'seconds, default 1' },
                    },
                    required: ['roll', 'pitch', 'yaw'],
                },
            },
        },
        {
            type: 'function',
            function: {
                name: 'move_antennas',
                description: 'Move your two antennas, in degrees (0 = upright, positive = rotate forward/out). '
                    + 'Antennas are very expressive: perk them up when happy or curious, droop them when sad.',
                parameters: {
                    type: 'object',
                    properties: {
                        right: { type: 'number' }, left: { type: 'number' },
                        duration: { type: 'number', description: 'seconds, default 0.6' },
                    },
                    required: ['right', 'left'],
                },
            },
        },
        {
            type: 'function',
            function: {
                name: 'turn_body',
                description: `Rotate your whole body on its base, in degrees (positive = left, limit ±${LIMITS.body}).`,
                parameters: {
                    type: 'object',
                    properties: { yaw: { type: 'number' }, duration: { type: 'number' } },
                    required: ['yaw'],
                },
            },
        },
        {
            type: 'function',
            function: {
                name: 'look',
                description: 'Take a picture with your camera to see what is in front of you.',
                parameters: { type: 'object', properties: {} },
            },
        },
        {
            type: 'function',
            function: {
                name: 'get_pose',
                description: 'Read your current head, antenna and body position.',
                parameters: { type: 'object', properties: {} },
            },
        },
        {
            type: 'function',
            function: {
                name: 'wake_up',
                description: 'Wake up (motors on, head up). Needed before moving if you are asleep.',
                parameters: { type: 'object', properties: {} },
            },
        },
        {
            type: 'function',
            function: {
                name: 'go_to_sleep',
                description: 'Go to sleep (head down, motors relaxed).',
                parameters: { type: 'object', properties: {} },
            },
        },
    ];
    if (emotions.length) {
        specs.push({
            type: 'function',
            function: {
                name: 'play_emotion',
                description: 'Act out a feeling with your body (motion and sound). '
                    + 'Writing the same word in [brackets] in your reply does the same.',
                parameters: {
                    type: 'object',
                    properties: { name: { type: 'string', enum: emotions } },
                    required: ['name'],
                },
            },
        });
    }
    return ctx.canSee?.() === false ? specs.filter((s) => s.function.name !== 'look') : specs;
}

export async function runTool(ctx: ToolContext, name: string, rawArgs: string): Promise<ToolResult> {
    let args: Record<string, unknown> = {};
    try {
        args = rawArgs ? JSON.parse(rawArgs) : {};
    } catch {
        return { text: `error: arguments were not valid JSON: ${rawArgs}` };
    }
    const { robot } = ctx;
    if (robot.state !== 'streaming') return { text: 'error: not connected to the robot' };

    switch (name) {
        case 'move_head': {
            const roll = clamp(args.roll, LIMITS.roll);
            const pitch = clamp(args.pitch, LIMITS.pitch);
            const yaw = clamp(args.yaw, LIMITS.yaw);
            const d = duration(args.duration);
            robot.gotoTarget({ head: rpyToMatrix(roll, pitch, yaw).flat(), duration: d });
            await sleep(d * 1000);
            return { text: `ok, head at roll ${roll}°, pitch ${pitch}°, yaw ${yaw}°` };
        }
        case 'move_antennas': {
            const right = clamp(args.right, LIMITS.antenna);
            const left = clamp(args.left, LIMITS.antenna);
            const d = args.duration === undefined ? 0.6 : duration(args.duration);
            robot.gotoTarget({ antennas: [degToRad(right), degToRad(left)], duration: d });
            await sleep(d * 1000);
            return { text: `ok, antennas at right ${right}°, left ${left}°` };
        }
        case 'turn_body': {
            const yaw = clamp(args.yaw, LIMITS.body);
            const d = args.duration === undefined ? 1.5 : duration(args.duration);
            robot.gotoTarget({ body_yaw: degToRad(yaw), duration: d });
            await sleep(d * 1000);
            return { text: `ok, body at ${yaw}°` };
        }
        case 'look': {
            const image = ctx.snapshot();
            return image
                ? { text: 'Picture taken; it is attached in the next message.', image }
                : { text: 'error: no camera image yet' };
        }
        case 'get_pose':
            return { text: JSON.stringify(currentPose(robot)) };
        case 'wake_up':
            await robot.wakeUp();
            window.dispatchEvent(new CustomEvent('studio:awake'));
            return { text: 'ok, awake' };
        case 'go_to_sleep':
            await robot.gotoSleep(); // (the typed chat only answers while the conversation app is off)
            window.dispatchEvent(new CustomEvent('studio:privacy'));
            window.dispatchEvent(new CustomEvent('studio:private'));
            return { text: 'ok, asleep' };
        case 'play_emotion': {
            const want = String(args.name ?? '');
            const groups = groupMoves(ctx.emotions());
            const feeling = feelingFor(want, groups);
            const move = feeling ? pickTake(groups.get(feeling) ?? []) : undefined;
            if (!move) return { text: `error: unknown feeling ${want}` };
            robot.playRecordedMove(move, { dataset: EMOTIONS_DATASET, initialGotoDuration: 0.5 });
            return { text: `acting out ${feeling}` };
        }
        default:
            return { text: `error: unknown tool ${name}` };
    }
}
