/** The conversation loop: model → tool calls on the robot → model → reply. */
import { api, type ChatMessage } from './api.js';
import { runTool, toolSpecs, type ToolContext } from './tools.js';

export const DEFAULT_SYSTEM_PROMPT = `You are Reachy Mini, a small expressive desktop robot with a head that can \
look around, two antennas, a rotating body, a camera and a speaker. You talk with the people in \
front of you. Keep replies short and conversational (one to three sentences) because they are \
spoken aloud; no markdown, lists or emoji. Use your tools to be expressive: look at things, \
move your head and antennas to show emotion, and take a picture with "look" whenever the person \
refers to something you would need to see. Never describe a picture you have not taken.`;

/** The typed chat with one of the personalities: who Reachy is, then how this chat works. */
export const personaPrompt = (label: string, instructions: string) => `${instructions.trim()}

You are Reachy Mini, a small expressive desktop robot, with the personality above ("${label}"): stay in it. \
You have a head that can look around, two antennas, a rotating body, a camera and a speaker. People \
type to you or talk to you, and your replies are spoken aloud: keep them short and conversational (one \
to three sentences), without markdown, lists or emoji. Use your tools to be expressive, and take a \
picture with "look" whenever the person refers to something you would need to see. Never describe a \
picture you have not taken.`;

/** Goes last, so it wins over what is said about taking pictures above. */
const CANT_SEE = `

Right now you can't see: there is no "look" tool, and no pictures reach you. If someone asks what you \
see, say that you can't see at the moment. Never guess.`;

const MAX_TOOL_ROUNDS = 6;

export interface AgentEvents {
    onToolCall?: (name: string, args: string) => void;
    onToolResult?: (name: string, result: string) => void;
    /** The model turned out not to take pictures (it answered without them). */
    onTextOnly?: () => void;
    /** The server failed on a picture, for a reason of its own; this answer was made without it. */
    onPictureSkipped?: () => void;
}

export class Agent {
    messages: ChatMessage[] = [];
    model = '';
    attachFrame = false;

    constructor(private readonly ctx: ToolContext, private systemPrompt: string) {
        this.reset();
    }

    /** Another personality from here on; what was said stays. */
    setPrompt(systemPrompt: string): void {
        this.systemPrompt = systemPrompt || DEFAULT_SYSTEM_PROMPT;
        this.messages[0] = { role: 'system', content: this.systemPrompt };
    }

    reset(systemPrompt = this.systemPrompt): void {
        this.systemPrompt = systemPrompt || DEFAULT_SYSTEM_PROMPT;
        this.messages = [{ role: 'system', content: this.systemPrompt }];
    }

    /** Send one user turn; resolves with the assistant's final text. */
    async send(text: string, events: AgentEvents = {}): Promise<string> {
        this.messages = this._trimmed(); // what is no longer sent (old pictures above all) needn't be kept
        const frame = this.attachFrame && this.ctx.canSee?.() !== false ? this.ctx.snapshot() : null;
        this.messages.push(frame
            ? {
                role: 'user',
                content: [
                    { type: 'text', text },
                    { type: 'image_url', image_url: { url: frame } },
                ],
            }
            : { role: 'user', content: text });

        // The robot's feelings change with the robot: tell the AI each turn which it can act out.
        for (let round = 0; round <= MAX_TOOL_ROUNDS; round++) {
            // Each round, because the model can turn out not to see in the middle of an answer.
            const blind = this.ctx.canSee?.() === false ? CANT_SEE : '';
            this.messages[0] = { role: 'system', content: this.systemPrompt + (this.ctx.promptExtra?.() ?? '') + blind };
            const tools = round < MAX_TOOL_ROUNDS ? toolSpecs(this.ctx) : undefined;
            const res = await api.chat({
                ...(this.model ? { model: this.model } : {}),
                messages: this._trimmed(),
                ...(tools ? { tools } : {}),
            });
            if (res.textOnly && this.ctx.canSee?.() !== false) events.onTextOnly?.();
            else if (res.pictureSkipped) events.onPictureSkipped?.();
            const msg = res.choices?.[0]?.message;
            if (!msg) throw new Error('empty reply from the model');
            const assistant: ChatMessage = { role: 'assistant', content: msg.content ?? null };
            if (msg.tool_calls?.length) assistant.tool_calls = msg.tool_calls;
            this.messages.push(assistant);

            if (!msg.tool_calls?.length) return textOf(msg.content);

            const images: string[] = [];
            for (const call of msg.tool_calls) {
                events.onToolCall?.(call.function.name, call.function.arguments);
                let resultText: string;
                try {
                    const result = await runTool(this.ctx, call.function.name, call.function.arguments);
                    resultText = result.text;
                    if (result.image) images.push(result.image);
                } catch (e) {
                    resultText = `error: ${(e as Error).message}`;
                }
                events.onToolResult?.(call.function.name, resultText);
                this.messages.push({ role: 'tool', tool_call_id: call.id, name: call.function.name, content: resultText });
            }
            // Tool results can't carry images in the OpenAI format: attach
            // pictures as a user message the model sees next round.
            for (const url of images) {
                this.messages.push({
                    role: 'user',
                    content: [
                        { type: 'text', text: '[camera picture]' },
                        { type: 'image_url', image_url: { url } },
                    ],
                });
            }
        }
        return '';
    }

    /** Keep the system prompt + recent turns; drop old pictures to save context. */
    private _trimmed(): ChatMessage[] {
        const [system, ...rest] = this.messages;
        let recent = rest.slice(-40);
        // Never start on a tool result: its assistant tool_call would be missing.
        while (recent.length && recent[0]!.role === 'tool') recent = recent.slice(1);
        let imagesLeft = 2;
        const out: ChatMessage[] = [];
        for (let i = recent.length - 1; i >= 0; i--) {
            const m = recent[i]!;
            if (Array.isArray(m.content) && m.content.some((p) => p.type === 'image_url')) {
                if (imagesLeft > 0) {
                    imagesLeft--;
                    out.unshift(m);
                } else {
                    out.unshift({ ...m, content: m.content.filter((p) => p.type === 'text') });
                }
            } else {
                out.unshift(m);
            }
        }
        return [system!, ...out];
    }
}

function textOf(content: ChatMessage['content']): string {
    if (typeof content === 'string') return content.trim();
    if (Array.isArray(content)) {
        return content.map((p) => (p.type === 'text' ? p.text : '')).join(' ').trim();
    }
    return '';
}
