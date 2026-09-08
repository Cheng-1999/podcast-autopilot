import { afterEach, describe, expect, it, vi } from "vitest";
import { loadWavWindow, parseWavHeader, summarizePcm, type WavFormat } from "../src/editor/wavPeaks";
const format: WavFormat = { channels: 1, rate: 4, bits: 16, float: false, frameBytes: 2, offset: 44, size: 16 };
function header() {
  const bytes = new ArrayBuffer(44), view = new DataView(bytes);
  for (const [pos, text] of [[0, "RIFF"], [8, "WAVE"], [12, "fmt "], [36, "data"]] as const) for (let i = 0; i < text.length; i++) view.setUint8(pos + i, text.charCodeAt(i));
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, 4, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true); view.setUint32(40, 16, true);
  return bytes;
}
afterEach(() => vi.unstubAllGlobals());
describe("bounded WAV waveform", () => {
  it("reads the PCM header and rejects unsupported or truncated files", () => {
    expect(parseWavHeader(header())).toEqual(format);
    expect(() => parseWavHeader(new ArrayBuffer(8))).toThrow();
    const invalid = header(); new DataView(invalid).setUint16(20, 7, true);
    expect(() => parseWavHeader(invalid)).toThrow("Unsupported");
  });
  it("preserves real silence, transient extrema and RMS instead of stretching blocks", () => {
    const data = new Int16Array([0, 0, -12000, 6000, 0, 0, 3000, -3000]);
    const result = summarizePcm(data.buffer, format, 4);
    expect(result.peaks).toEqual([[0, 0], [-12000, 6000], [0, 0], [-3000, 3000]]);
    expect(result.rms[1]).toBeCloseTo(Math.sqrt(90_000_000));
    expect(result.rms[2]).toBe(0);
  });
  it("does not cancel antiphase stereo", () => {
    const result = summarizePcm(new Int16Array([12000, -12000, -12000, 12000]).buffer, { ...format, channels: 2, frameBytes: 4 }, 1);
    expect(result.peaks).toEqual([[-12000, 12000]]);
    expect(result.rms).toEqual([12000]);
  });
  it("keeps left and right transients separate, with the same amplitude scale", () => {
    const result = summarizePcm(new Int16Array([12000, 0, -6000, 0, 0, 3000, 0, -3000]).buffer, { ...format, channels: 2, frameBytes: 4 }, 2);
    expect(result.channels[0].peaks).toEqual([[-6000, 12000], [0, 0]]);
    expect(result.channels[1].peaks).toEqual([[0, 0], [-3000, 3000]]);
    expect(result.channels[0].rms[1]).toBe(0);
    expect(result.channels[1].rms[1]).toBe(3000);
    expect(summarizePcm(new Int16Array([0, 12000]).buffer, format, 1).channels).toHaveLength(1);
  });
  it("decodes signed 24/32-bit PCM and float without per-window normalization", () => {
    const pcm24 = new Uint8Array([0, 0, 64, 0, 0, 192]);
    expect(summarizePcm(pcm24.buffer, { ...format, bits: 24, frameBytes: 3 }, 1).peaks).toEqual([[-16384, 16384]]);
    expect(summarizePcm(new Int32Array([1073741824, -1073741824]).buffer, { ...format, bits: 32, frameBytes: 4 }, 1).peaks).toEqual([[-16384, 16384]]);
    expect(summarizePcm(new Float32Array([0.25, -0.5]).buffer, { ...format, bits: 32, frameBytes: 4, float: true }, 1).peaks).toEqual([[-16384, 8192]]);
  });
  it("requests only the header and selected frame-aligned interval", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(new Response(header(), { status: 206, headers: { "Content-Range": "bytes 0-43/60" } }))
      .mockResolvedValueOnce(new Response(new Int16Array([0, 12000, 0, 0]).buffer, { status: 206, headers: { "Content-Range": "bytes 52-59/60" } }));
    vi.stubGlobal("fetch", fetcher);
    expect((await loadWavWindow("/audio", 1, 2, 4)).peaks).toEqual([[0, 0], [12000, 12000], [0, 0], [0, 0]]);
    expect(fetcher.mock.calls[1][1].headers.Range).toBe("bytes=52-59");
  });
  it("rejects whole-file responses and unbounded intervals", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("not a partial response")));
    await expect(loadWavWindow("/audio", 0, 1, 4)).rejects.toThrow("range request failed");
    await expect(loadWavWindow("/audio", 0, 121, 4)).rejects.toThrow("Invalid waveform");
  });
});
