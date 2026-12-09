export type MonitorMode = "stereo" | "left" | "right";

/** Matrix order: L->L, L->R, R->L, R->R. Solo preserves source amplitude. */
export const monitorMatrix = (mode: MonitorMode) => mode === "left" ? [1, 1, 0, 0] : mode === "right" ? [0, 0, 1, 1] : [1, 0, 0, 1];

export function createMonitorRouting(context: BaseAudioContext, source: AudioNode) {
  const splitter = context.createChannelSplitter(2);
  const merger = context.createChannelMerger(2);
  const gains = Array.from({ length: 4 }, (_, i) => {
    const gain = context.createGain();
    gain.gain.value = monitorMatrix("stereo")[i];
    splitter.connect(gain, Math.floor(i / 2));
    gain.connect(merger, 0, i % 2);
    return gain;
  });
  source.connect(splitter);
  merger.connect(context.destination);
  return {
    setMode(mode: MonitorMode, immediate = false) {
      monitorMatrix(mode).forEach((value, index) => {
        const param = gains[index].gain;
        param.cancelScheduledValues(context.currentTime);
        if (immediate) param.setValueAtTime(value, context.currentTime);
        else param.setTargetAtTime(value, context.currentTime, 0.005);
      });
    },
    disconnect() { source.disconnect(splitter); splitter.disconnect(); gains.forEach(gain => gain.disconnect()); merger.disconnect(); },
  };
}

export class ChannelMonitor {
  private context: AudioContext;
  private routing: ReturnType<typeof createMonitorRouting>;
  constructor(element: HTMLAudioElement) {
    this.context = new AudioContext();
    const source = this.context.createMediaElementSource(element);
    this.routing = createMonitorRouting(this.context, source);
  }
  async setMode(mode: MonitorMode) {
    await this.context.resume();
    this.routing.setMode(mode);
  }
  async resume() { await this.context.resume(); }
  dispose() { this.routing.disconnect(); void this.context.close().catch(() => {}); }
}
