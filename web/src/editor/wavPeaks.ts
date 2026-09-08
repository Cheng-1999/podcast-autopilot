/** Read only the visible PCM WAV interval; never decode an hour-long file in RAM. */
export interface WavFormat { channels: number; rate: number; bits: number; float: boolean; frameBytes: number; offset: number; size: number }
const tag = (view: DataView, offset: number) => String.fromCharCode(...new Uint8Array(view.buffer, view.byteOffset + offset, 4));
export function parseWavHeader(buffer: ArrayBuffer): WavFormat {
  const view = new DataView(buffer);
  if (view.byteLength < 12 || tag(view, 0) !== "RIFF" || tag(view, 8) !== "WAVE") throw new Error("Unsupported WAV");
  let format: Omit<WavFormat, "offset" | "size"> | undefined;
  for (let pos = 12; pos + 8 <= view.byteLength;) {
    const kind = tag(view, pos), size = view.getUint32(pos + 4, true), begin = pos + 8;
    if (kind === "data" && format) return { ...format, offset: begin, size };
    if (kind === "fmt " && size >= 16 && begin + size <= view.byteLength) {
      let codec = view.getUint16(begin, true);
      if (codec === 0xfffe && size >= 40) codec = view.getUint16(begin + 24, true);
      const channels = view.getUint16(begin + 2, true), rate = view.getUint32(begin + 4, true);
      const frameBytes = view.getUint16(begin + 12, true), bits = view.getUint16(begin + 14, true);
      if (![1, 3].includes(codec) || ![16, 24, 32].includes(bits) || (codec === 3 && bits !== 32) || channels < 1 || channels > 32 || rate < 1 || frameBytes !== channels * bits / 8) throw new Error("Unsupported PCM format");
      format = { channels, rate, frameBytes, bits, float: codec === 3 };
    }
    pos = begin + size + size % 2;
  }
  throw new Error("WAV header exceeds read limit");
}

/** Composite channel peaks preserve antiphase stereo; RMS shows average energy. */
export function summarizePcm(buffer: ArrayBuffer, format: WavFormat, buckets: number) {
  const view = new DataView(buffer), frames = Math.floor(buffer.byteLength / format.frameBytes);
  const peaks: number[][] = [], rms: number[] = [];
  const channels = Array.from({ length: format.channels }, () => ({ peaks: [] as number[][], rms: [] as number[] }));
  for (let column = 0; column < buckets; column++) {
    const from = Math.floor(column * frames / buckets), to = Math.floor((column + 1) * frames / buckets);
    let low = Infinity, high = -Infinity, energy = 0;
    const lows = new Float64Array(format.channels).fill(Infinity), highs = new Float64Array(format.channels).fill(-Infinity), energies = new Float64Array(format.channels);
    for (let frame = from; frame < to; frame++) for (let channel = 0; channel < format.channels; channel++) {
      const pos = frame * format.frameBytes + channel * format.bits / 8;
      let sample: number;
      if (format.float) sample = view.getFloat32(pos, true);
      else if (format.bits === 16) sample = view.getInt16(pos, true) / 32768;
      else if (format.bits === 24) sample = ((view.getUint8(pos) | view.getUint8(pos + 1) << 8 | view.getInt8(pos + 2) << 16)) / 8388608;
      else sample = view.getInt32(pos, true) / 2147483648;
      if (!Number.isFinite(sample)) sample = 0;
      low = Math.min(low, sample); high = Math.max(high, sample); energy += sample * sample;
      lows[channel] = Math.min(lows[channel], sample); highs[channel] = Math.max(highs[channel], sample); energies[channel] += sample * sample;
    }
    peaks.push(to > from ? [low * 32768, high * 32768] : [0, 0]);
    rms.push(to > from ? Math.sqrt(energy / ((to - from) * format.channels)) * 32768 : 0);
    channels.forEach((channel, index) => {
      channel.peaks.push(to > from ? [lows[index] * 32768, highs[index] * 32768] : [0, 0]);
      channel.rms.push(to > from ? Math.sqrt(energies[index] / (to - from)) * 32768 : 0);
    });
  }
  return { peaks, rms, channels };
}

async function range(url: string, start: number, end: number, signal?: AbortSignal) {
  const response = await fetch(url, { headers: { Range: `bytes=${start}-${end}` }, signal, cache: "no-store" });
  const match = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(response.headers.get("Content-Range") ?? "");
  if (response.status !== 206 || !match || Number(match[1]) !== start || Number(match[2]) > end) {
    await response.body?.cancel();
    throw new Error("Audio range request failed");
  }
  const buffer = await response.arrayBuffer();
  if (buffer.byteLength !== Number(match[2]) - start + 1) throw new Error("Incomplete audio range");
  return buffer;
}

export async function loadWavWindow(url: string, start: number, end: number, buckets: number, signal?: AbortSignal) {
  if (![start, end].every(Number.isFinite) || start < 0 || end <= start || end - start > 120 || !Number.isInteger(buckets) || buckets < 1 || buckets > 4000) throw new Error("Invalid waveform window");
  const format = parseWavHeader(await range(url, 0, 65535, signal));
  const first = Math.floor(start * format.rate), last = Math.min(Math.ceil(end * format.rate), Math.floor(format.size / format.frameBytes));
  const size = (last - first) * format.frameBytes;
  if (size <= 0 || size > 64 * 1024 * 1024 || end > format.size / format.frameBytes / format.rate + 0.01) throw new Error("Audio window exceeds bounds");
  const bytes = await range(url, format.offset + first * format.frameBytes, format.offset + last * format.frameBytes - 1, signal);
  if (bytes.byteLength !== size) throw new Error("Incomplete audio window");
  return { ...summarizePcm(bytes, format, buckets), start, end };
}
