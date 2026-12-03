import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { toolList } from '../src/mcp';

// Written by Studio's tests (tests/test_tool_parity.py): its MCP server's tools.
const studio = JSON.parse(readFileSync(new URL('./studio-tools.json', import.meta.url), 'utf8')) as
    Array<{ name: string; params: string[]; required: string[]; readOnly: boolean }>;

describe('MCP tools', () => {
    it('match Studio’s MCP server (names, parameters, required, read-only)', () => {
        const mine = toolList().map((t) => ({
            name: t.name,
            params: Object.keys(t.inputSchema.properties).sort(),
            required: [...(t.inputSchema.required ?? [])].sort(),
            readOnly: t.annotations.readOnlyHint,
        }));
        expect(mine).toEqual(studio);
    });
});
