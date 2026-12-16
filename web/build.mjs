// Bundle the web UI into web/dist/ (index.html + assets/app.js + assets/app.css).
// SDK_DIR points at the `ts/` folder of the reachy_mini fork (local mode SDK).
import { build } from 'esbuild';
import { copyFileSync, mkdirSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const sdkDir = resolve(process.env.SDK_DIR || resolve(here, '../../reachy_mini/ts'));
const out = resolve(here, 'dist');
const stub = resolve(here, 'node-stub.js');
mkdirSync(resolve(out, 'assets'), { recursive: true });

await build({
    entryPoints: [resolve(here, 'src/main.ts')],
    bundle: true,
    format: 'iife',
    target: 'es2022',
    minify: true,
    sourcemap: true,
    outfile: resolve(out, 'assets/app.js'),
    alias: {
        '@pollen-robotics/reachy-mini-sdk': resolve(sdkDir, 'reachy-mini-sdk.ts'),
        // The SDK's (unused here) Hugging Face login code references node built-ins.
        ...Object.fromEntries(['fs', 'fs/promises', 'stream', 'url', 'crypto'].map((m) => [m, stub])),
    },
    nodePaths: [resolve(sdkDir, 'node_modules')],
    logLevel: 'warning',
});
copyFileSync(resolve(here, 'src/app.css'), resolve(out, 'assets/app.css'));
copyFileSync(resolve(here, 'index.html'), resolve(out, 'index.html'));
// The robot's 3D model, made from its URDF by tools/robot_model/export.py.
for (const f of ['robot.glb', 'robot.json']) copyFileSync(resolve(here, 'model', f), resolve(out, 'assets', f));
writeFileSync(resolve(out, 'assets/.built'), new Date().toISOString());
console.log(`web UI built into ${out} (SDK from ${sdkDir})`);
