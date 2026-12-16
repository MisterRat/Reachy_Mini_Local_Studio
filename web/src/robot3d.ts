// Live 3D view of the robot, plus where sound is coming from.
//
// The model (assets/robot.glb + robot.json) is built from the robot's own URDF by
// tools/robot_model/export.py. Groups in the model move together:
//   foot (fixed), body (turns with body yaw), horn_1..6 (the six head motors' arms),
//   head (the moving head and everything on it), antenna_left / antenna_right.
// robot.json holds the frames needed to place them and to draw the six rods.

import * as THREE from 'three';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { toCreasedNormals } from 'three/examples/jsm/utils/BufferGeometryUtils.js';

/** What the view needs from the robot; every field is optional. */
export interface PoseState {
    /** Row-major 4×4 head pose, metres, as the daemon reports it. */
    head?: number[];
    /** [right, left] antenna angles, radians. */
    antennas?: number[];
    /** [body yaw, motor 1..6], radians. */
    head_joint_positions?: number[];
    body_yaw?: number;
    /** ReSpeaker angle, radians: 0 = left, π/2 = front, π = right. */
    doa?: { angle: number; speech_detected: boolean } | null;
}

interface Frames {
    yaw: { T: number[]; axis: number[] };
    head_in_xl330: number[];
    antenna_right: { T: number[]; axis: number[] };
    antenna_left: { T: number[]; axis: number[] };
    horns: { T: number[]; axis: number[]; tip: number[]; head_point: number[] }[];
    xl330_rest: number[];
}

/** The daemon reports the head height relative to its resting height. */
export const HEAD_Z_OFFSET = 0.177;

const mat = (m: number[]) => new THREE.Matrix4().set(...(m as [
    number, number, number, number, number, number, number, number,
    number, number, number, number, number, number, number, number]));

const rot = (axis: number[], angle: number) =>
    new THREE.Matrix4().makeRotationAxis(new THREE.Vector3(axis[0], axis[1], axis[2]).normalize(), angle);

/** Unit vector (robot frame: x front, y left) the sound comes from, for a ReSpeaker angle. */
export function doaDirection(angle: number): [number, number] {
    return [Math.sin(angle), Math.cos(angle)];
}

/** Human words for a ReSpeaker angle, e.g. "front", "left", "front-right". */
export function doaLabel(angle: number): string {
    const deg = (angle * 180) / Math.PI;
    if (deg < 22.5) return 'left';
    if (deg < 67.5) return 'front-left';
    if (deg <= 112.5) return 'front';
    if (deg <= 157.5) return 'front-right';
    return 'right';
}

export class RobotView {
    private renderer: THREE.WebGLRenderer;
    private scene = new THREE.Scene();
    private camera = new THREE.PerspectiveCamera(35, 1, 0.01, 10);
    private groups: Record<string, THREE.Object3D> = {};
    private frames: Frames | null = null;
    private rods: THREE.Mesh[] = [];
    private rodLength = 0.085;
    private solved: number[] = [0, 0, 0, 0, 0, 0];
    private arrow: THREE.Group;
    private arrowMat: THREE.MeshBasicMaterial;
    private state: PoseState = {};
    private dirty = true;
    private raf = 0;
    private orbit = { yaw: -0.6, pitch: 0.35, dist: 0.85 };
    private observer: ResizeObserver;
    private faults = new Set<string>();

    constructor(private host: HTMLElement) {
        this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
        this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
        host.appendChild(this.renderer.domElement);
        this.camera.up.set(0, 0, 1);

        this.scene.add(new THREE.HemisphereLight(0xffffff, 0x445066, 2.2));
        const sun = new THREE.DirectionalLight(0xffffff, 1.6);
        sun.position.set(0.6, -0.4, 1);
        this.scene.add(sun);

        const ground = new THREE.Mesh(new THREE.CircleGeometry(0.2, 64),
            new THREE.MeshBasicMaterial({ color: 0x8090a0, transparent: true, opacity: 0.12 }));
        ground.position.z = -0.002;
        this.scene.add(ground);

        // Sound-direction arrow: lies on the ground ring, points from the robot toward the sound.
        this.arrowMat = new THREE.MeshBasicMaterial({ color: 0x3b82f6, transparent: true, opacity: 0.35 });
        const shaft = new THREE.Mesh(new THREE.BoxGeometry(0.07, 0.008, 0.002), this.arrowMat);
        shaft.position.x = 0.15;
        const headShape = new THREE.Shape([new THREE.Vector2(0, 0.02), new THREE.Vector2(0.035, 0), new THREE.Vector2(0, -0.02)]);
        const tip = new THREE.Mesh(new THREE.ShapeGeometry(headShape), this.arrowMat);
        tip.position.x = 0.185;
        this.arrow = new THREE.Group();
        this.arrow.add(shaft, tip);
        this.arrow.position.z = 0.001;
        this.arrow.visible = false;
        this.scene.add(this.arrow);

        this.bindOrbit();
        this.observer = new ResizeObserver(() => { this.resize(); });
        this.observer.observe(host);
        this.resize();
    }

    async load(base = 'assets'): Promise<void> {
        const [gltf, frames] = await Promise.all([
            new GLTFLoader().loadAsync(`${base}/robot.glb`),
            fetch(`${base}/robot.json`).then((r) => r.json() as Promise<Frames>),
        ]);
        this.frames = frames;
        const root = gltf.scene;
        root.traverse((o) => {
            const m = o as THREE.Mesh;
            if (m.isMesh) {
                const old = m.material as THREE.MeshStandardMaterial;
                m.material = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.6, metalness: 0.05, color: old.color ?? 0xffffff });
                // Smooth curved parts, keep the sharp edges of the printed shells.
                m.geometry = toCreasedNormals(m.geometry, Math.PI / 6);
            }
        });
        for (const name of ['foot', 'body', 'head', 'antenna_left', 'antenna_right', ...frames.horns.map((_, i) => `horn_${i + 1}`)]) {
            const g = root.getObjectByName(name);
            if (!g) continue;
            g.matrixAutoUpdate = false;
            this.groups[name] = g;
        }
        // The model is exported in the robot's own z-up frame, so no axis change is needed.
        this.scene.add(root);

        const rodMat = new THREE.MeshStandardMaterial({ color: 0x9aa3ad, roughness: 0.4, metalness: 0.5 });
        const rodGeo = new THREE.CylinderGeometry(0.0022, 0.0022, 1, 8);
        rodGeo.translate(0, 0.5, 0);
        for (let i = 0; i < frames.horns.length; i++) {
            const rod = new THREE.Mesh(rodGeo, rodMat);
            rod.matrixAutoUpdate = false;
            this.rods.push(rod);
            this.scene.add(rod);
        }
        // The rods are rigid: measure them once in the resting pose.
        const h0 = frames.horns[0];
        if (h0) {
            const tip = new THREE.Vector3(...h0.tip).applyMatrix4(mat(frames.yaw.T).multiply(mat(h0.T)));
            const end = new THREE.Vector3(...h0.head_point).applyMatrix4(mat(frames.xl330_rest));
            this.rodLength = tip.distanceTo(end);
        }
        this.setFaults([...this.faults]);
        this.dirty = true;
        this.start();
    }

    /**
     * Motor angle that puts a horn's rod end where the head needs it, for robots
     * that report the head pose but not the motor angles.
     */
    private solveHorn(i: number, body: THREE.Matrix4, headPoint: THREE.Vector3): number {
        const h = this.frames!.horns[i]!;
        const base = body.clone().multiply(mat(h.T));
        const tip = new THREE.Vector3(...h.tip);
        const err = (q: number) =>
            Math.abs(tip.clone().applyMatrix4(base.clone().multiply(rot(h.axis, q))).distanceTo(headPoint) - this.rodLength);
        // Coarse scan of the motor's range, nearest to the last answer on ties, then refine.
        let best = this.solved[i] ?? 0;
        let bestErr = err(best);
        for (let q = -0.84; q <= 1.4; q += 0.04) {
            const e = err(q);
            if (e < bestErr - 1e-4) { best = q; bestErr = e; }
        }
        for (let step = 0.02; step > 1e-4; step /= 2) {
            for (const q of [best - step, best + step]) {
                const e = err(q);
                if (e < bestErr) { best = q; bestErr = e; }
            }
        }
        this.solved[i] = best;
        return best;
    }

    /** Feed a new state; missing fields keep their last value. */
    update(s: PoseState): void {
        this.state = { ...this.state, ...s };
        if ('doa' in s) this.state.doa = s.doa;
        this.dirty = true;
    }

    /** Pose every group from the current state (exposed for tests). */
    pose(): void {
        const f = this.frames;
        if (!f) return;
        const s = this.state;
        const joints = s.head_joint_positions ?? [];
        const yaw = s.body_yaw ?? joints[0] ?? 0;

        const set = (name: string, m: THREE.Matrix4) => {
            const g = this.groups[name];
            if (g) { g.matrix.copy(m); g.matrixWorldNeedsUpdate = true; }
        };
        set('foot', new THREE.Matrix4());
        const body = mat(f.yaw.T).multiply(rot(f.yaw.axis, yaw));
        set('body', body);

        // Head: the daemon's pose is the "head" frame, measured from the resting height.
        let xl: THREE.Matrix4;
        if (s.head && s.head.length === 16) {
            const h = mat(s.head);
            h.elements[14] += HEAD_Z_OFFSET;
            xl = h.multiply(mat(f.head_in_xl330).invert());
        } else {
            xl = mat(f.xl330_rest);
        }
        set('head', xl);
        const ant = s.antennas ?? [0, 0];
        set('antenna_right', xl.clone().multiply(mat(f.antenna_right.T)).multiply(rot(f.antenna_right.axis, ant[0] ?? 0)));
        set('antenna_left', xl.clone().multiply(mat(f.antenna_left.T)).multiply(rot(f.antenna_left.axis, ant[1] ?? 0)));

        const up = new THREE.Vector3(0, 1, 0);
        const haveJoints = joints.length >= 7;
        f.horns.forEach((h, i) => {
            const b = new THREE.Vector3(...h.head_point).applyMatrix4(xl);
            const angle = haveJoints ? joints[i + 1]! : this.solveHorn(i, body, b);
            const horn = body.clone().multiply(mat(h.T)).multiply(rot(h.axis, angle));
            set(`horn_${i + 1}`, horn);
            const a = new THREE.Vector3(...h.tip).applyMatrix4(horn);
            const d = b.clone().sub(a);
            const len = d.length();
            const q = new THREE.Quaternion().setFromUnitVectors(up, d.normalize());
            const rod = this.rods[i];
            if (!rod) return;
            rod.matrix.compose(a, q, new THREE.Vector3(1, len, 1));
            rod.matrixWorldNeedsUpdate = true;
        });

        // Sound direction. The microphones are in the head, so turn with the head's heading.
        const doa = s.doa;
        if (doa && Number.isFinite(doa.angle)) {
            const fwd = new THREE.Vector3(1, 0, 0).transformDirection(xl.clone().multiply(mat(f.head_in_xl330)));
            const heading = Math.atan2(fwd.y, fwd.x);
            const [dx, dy] = doaDirection(doa.angle);
            this.arrow.rotation.set(0, 0, heading + Math.atan2(dy, dx));
            this.arrow.visible = true;
            this.arrowMat.opacity = doa.speech_detected ? 0.95 : 0.3;
            this.arrowMat.color.set(doa.speech_detected ? 0x22c55e : 0x3b82f6);
        } else {
            this.arrow.visible = false;
        }
    }

    private start() {
        const tick = () => {
            this.raf = requestAnimationFrame(tick);
            if (!this.dirty || !this.host.isConnected || this.host.offsetParent === null) return;
            this.dirty = false;
            this.pose();
            this.placeCamera();
            this.renderer.render(this.scene, this.camera);
        };
        cancelAnimationFrame(this.raf);
        tick();
    }

    private placeCamera() {
        const { yaw, pitch, dist } = this.orbit;
        const target = new THREE.Vector3(0, 0, 0.16);
        this.camera.position.set(
            target.x + dist * Math.cos(pitch) * Math.cos(yaw),
            target.y + dist * Math.cos(pitch) * Math.sin(yaw),
            target.z + dist * Math.sin(pitch));
        this.camera.lookAt(target);
    }

    private resize() {
        const w = this.host.clientWidth || 320;
        const h = this.host.clientHeight || 240;
        this.renderer.setSize(w, h, false);
        this.camera.aspect = w / h;
        this.camera.updateProjectionMatrix();
        this.dirty = true;
    }

    /** Drag to turn the view, wheel to zoom, double-click to reset. */
    private bindOrbit() {
        const el = this.renderer.domElement;
        let last: { x: number; y: number } | null = null;
        el.addEventListener('pointerdown', (e) => { last = { x: e.clientX, y: e.clientY }; el.setPointerCapture(e.pointerId); });
        el.addEventListener('pointerup', () => { last = null; });
        el.addEventListener('pointermove', (e) => {
            if (!last) return;
            this.orbit.yaw -= (e.clientX - last.x) * 0.01;
            this.orbit.pitch = Math.max(-0.2, Math.min(1.4, this.orbit.pitch + (e.clientY - last.y) * 0.01));
            last = { x: e.clientX, y: e.clientY };
            this.dirty = true;
        });
        el.addEventListener('wheel', (e) => {
            e.preventDefault();
            this.orbit.dist = Math.max(0.3, Math.min(1.5, this.orbit.dist * (e.deltaY > 0 ? 1.1 : 0.9)));
            this.dirty = true;
        }, { passive: false });
        el.addEventListener('dblclick', () => { this.orbit = { yaw: -0.6, pitch: 0.35, dist: 0.85 }; this.dirty = true; });
    }

    /** Show these model groups (e.g. "horn_3", "antenna_left") in red: their motor reports a fault. */
    setFaults(groups: string[]) {
        this.faults = new Set(groups);
        for (const [name, g] of Object.entries(this.groups)) {
            const bad = this.faults.has(name);
            g.traverse((o) => {
                const m = (o as THREE.Mesh).material as THREE.MeshStandardMaterial | undefined;
                if (m && 'emissive' in m) {
                    m.emissive.set(bad ? 0xff2a4a : 0x000000);
                    m.emissiveIntensity = bad ? 0.75 : 0;
                }
            });
        }
        this.dirty = true;
    }

    dispose() {
        cancelAnimationFrame(this.raf);
        this.observer.disconnect();
        this.renderer.dispose();
    }
}
