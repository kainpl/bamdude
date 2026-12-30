// @vitest-environment node
import { describe, it, expect } from 'vitest';
import { Readable, Writable } from 'node:stream';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { decodeGcode, main } from '../../part-render/io';
import { MAX_TARGET_SIDE } from '../../part-render/raster';

const FIXTURES = join(process.cwd(), '..', 'backend', 'app', 'data', 'render_probe');

async function run(input: Uint8Array) {
  const out: Buffer[] = [];
  const stdout = new Writable({ write(chunk, _enc, done) { out.push(Buffer.from(chunk)); done(); } });
  const code = await main(Readable.from([Buffer.from(input)]), stdout);
  const bytes = Buffer.concat(out);
  const frames: { kind: string; payload: Buffer }[] = [];
  for (let at = 0; at < bytes.length; ) {
    const len = bytes.readUInt32BE(at + 1);
    frames.push({ kind: String.fromCharCode(bytes[at]), payload: bytes.subarray(at + 5, at + 5 + len) });
    at += 5 + len;
  }
  return { code, frames };
}
const input = (jobLine: string, body: Uint8Array) => Buffer.concat([Buffer.from(jobLine + '\n'), Buffer.from(body)]);
const reason = (f: { payload: Buffer }) => JSON.parse(f.payload.toString()).reason;

describe('decodeGcode', () => {
  it('keeps one byte per character, so a non-ASCII name never doubles the plate in memory', () => {
    // a UTF-8 Cyrillic object name and stray cp1251 bytes: decoded as UTF-8 either turns the whole
    // string two-byte in V8; the renderer reads only ASCII, so latin1 loses nothing
    const bytes = Buffer.concat([
      Buffer.from('; object name: Кронштейн\n', 'utf8'), Buffer.from([0xcf, 0xf0, 0xe8, 0x80, 0x0a]), Buffer.from('G1 X1 Y2\n'),
    ]);
    const text = decodeGcode(bytes);
    expect(text.length).toBe(bytes.length);
    expect([...text].every((c) => c.charCodeAt(0) <= 0xff)).toBe(true);
    expect(text.endsWith('G1 X1 Y2\n')).toBe(true);
  });
});

describe('main', () => {
  const plate = readFileSync(join(FIXTURES, 'two-objects.gcode'));
  const jobLine = JSON.stringify({ size: 32, outputBytes: 8 * 2 ** 20, objects: [{ id: 101, mode: 'toolpath' }, { id: 202, mode: 'toolpath' }] });

  it('frames PNGs in job order and the manifest last', async () => {
    const { code, frames } = await run(input(jobLine, plate));
    expect(code).toBe(0);
    expect(frames.map((f) => f.kind)).toEqual(['P', 'P', 'M']);
    expect(frames[0].payload.readUInt32BE(0)).toBe(101);
    expect([...frames[0].payload.subarray(4, 8)]).toEqual([137, 80, 78, 71]);
    expect(JSON.parse(frames[2].payload.toString()).objects).toHaveLength(2);
  });

  it('decodes a G-code with stray non-UTF-8 bytes into the same render', async () => {
    // cp1251 bytes from an old slicer: invalid UTF-8, both on a line of their own and inside a real comment
    const stray = Buffer.from([0xcf, 0xf0, 0xe8]);
    const at = plate.toString('latin1').indexOf('generated for BamDude');
    expect(at).toBeGreaterThan(0);
    const dirty = Buffer.concat([
      Buffer.from('; object name: '), stray, Buffer.from('\n'), plate.subarray(0, at), stray, plate.subarray(at),
    ]);
    const clean = await run(input(jobLine, plate));
    const { code, frames } = await run(input(jobLine, dirty));
    expect(code).toBe(0);
    expect(frames.at(-1)!.kind).toBe('M');
    const objects = (f: typeof frames) => JSON.parse(f.at(-1)!.payload.toString()).objects;
    expect(objects(frames)).toEqual(objects(clean.frames)); // the same segments: same tools, sizes, PNG hashes
  });

  it('answers an unreadable job line with an E frame', async () => {
    const { code, frames } = await run(input('{not json', plate));
    expect(code).toBe(1);
    expect(frames.map((f) => f.kind)).toEqual(['E']);
    expect(reason(frames[0])).toBe('invalid_output');
  });

  it('answers a missing job line with an E frame', async () => {
    const { code, frames } = await run(Buffer.from('no newline at all'));
    expect(code).toBe(1);
    expect(reason(frames[0])).toBe('invalid_output');
  });

  it('reports a render target above the cap as memory_limit', async () => {
    // twice the cap (1 GiB), so that a lost cap fails this test instead of filling the machine's memory
    const huge = JSON.stringify({ size: MAX_TARGET_SIDE, outputBytes: 8 * 2 ** 20, objects: [{ id: 101, mode: 'toolpath' }] });
    const { code, frames } = await run(input(huge, plate));
    expect(code).toBe(1);
    expect(reason(frames[0])).toBe('memory_limit');
  });
});
