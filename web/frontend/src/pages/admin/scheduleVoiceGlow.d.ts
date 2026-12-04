export interface VoiceGlowController {
  start(stream: MediaStream): void
  recognize(): void
  hide(): void
  arm(): void
  connecting(): void
  setKnobX(px: number): void
  destroy(): void
}
export function createVoiceGlow(root: HTMLElement, label: HTMLElement, canvas: HTMLCanvasElement, knob: HTMLElement): VoiceGlowController | null
