/**
 * Audio plumbing:
 * - listen: record the ROBOT's microphone (its WebRTC audio track) and send
 *   it to speech-to-text. The browser's own mic is never touched, so the page
 *   works over plain http on the LAN.
 * - speak: synthesize text, then stream it to the ROBOT's speaker as the
 *   WebRTC outgoing audio track (optionally also play it in the browser).
 */
import type { ReachyMini } from '@pollen-robotics/reachy-mini-sdk';

import { api } from './api.js';

export class Voice {
    private _ctx: AudioContext | null = null;
    private _dest: MediaStreamAudioDestinationNode | null = null;
    private _attachedTo: ReachyMini | null = null;
    private _current: AudioBufferSourceNode | null = null;
    private _recorder: MediaRecorder | null = null;
    private _chunks: Blob[] = [];
    /** Also play speech through this computer's speakers. */
    monitor = false;

    private _ensureCtx(): AudioContext {
        if (!this._ctx) {
            this._ctx = new AudioContext();
            this._dest = this._ctx.createMediaStreamDestination();
        }
        if (this._ctx.state === 'suspended') void this._ctx.resume();
        return this._ctx;
    }

    /** Route our synthesized audio into the robot session (call after each (re)connect). */
    async attach(robot: ReachyMini): Promise<void> {
        this._ensureCtx();
        const track = this._dest!.stream.getAudioTracks()[0] ?? null;
        await robot.setOutgoingAudioTrack(track);
        this._attachedTo = robot;
    }

    get speaking(): boolean {
        return this._current !== null;
    }

    stopSpeaking(): void {
        try { this._current?.stop(); } catch { /* already stopped */ }
        this._current = null;
        this._attachedTo?.clearIncomingAudio();
    }

    /** Text-to-speech, played on the robot. Resolves when playback ends. */
    async speak(text: string, voice?: string): Promise<void> {
        const clean = text.replace(/[*_`#>]+/g, '').trim();
        if (!clean) return;
        const blob = await api.tts(clean, voice);
        const ctx = this._ensureCtx();
        const buffer = await ctx.decodeAudioData(await blob.arrayBuffer());
        this.stopSpeaking();
        const src = ctx.createBufferSource();
        src.buffer = buffer;
        src.connect(this._dest!);
        if (this.monitor) src.connect(ctx.destination);
        this._current = src;
        await new Promise<void>((resolve) => {
            src.onended = () => {
                if (this._current === src) this._current = null;
                resolve();
            };
            src.start();
        });
    }

    get listening(): boolean {
        return this._recorder?.state === 'recording';
    }

    /** Start recording the robot's microphone track. */
    startListening(robot: ReachyMini): void {
        const track = robot.robotAudioTrack;
        if (!track) throw new Error('no audio from the robot yet');
        if (this.listening) return;
        this.stopSpeaking(); // don't record ourselves
        const mime = ['audio/webm;codecs=opus', 'audio/ogg;codecs=opus', 'audio/webm', 'audio/mp4']
            .find((m) => MediaRecorder.isTypeSupported(m)) ?? '';
        this._chunks = [];
        this._recorder = new MediaRecorder(new MediaStream([track]), mime ? { mimeType: mime } : {});
        this._recorder.ondataavailable = (e) => { if (e.data.size) this._chunks.push(e.data); };
        this._recorder.start(250);
    }

    /** Stop recording and transcribe. Returns '' for silence. */
    async stopListening(): Promise<string> {
        const rec = this._recorder;
        if (!rec) return '';
        this._recorder = null;
        await new Promise<void>((resolve) => {
            rec.onstop = () => resolve();
            if (rec.state !== 'inactive') rec.stop(); else resolve();
        });
        const type = rec.mimeType || 'audio/webm';
        const blob = new Blob(this._chunks, { type });
        this._chunks = [];
        if (blob.size < 2000) return '';
        // Safari / macOS WebView record MP4 (AAC); Whisper-style servers take .m4a.
        const ext = type.includes('ogg') ? 'ogg' : type.includes('mp4') || type.includes('aac') ? 'm4a' : 'webm';
        const { text } = await api.stt(blob, `speech.${ext}`);
        return (text ?? '').trim();
    }
}
