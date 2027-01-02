export {}
declare global {
  interface Window {
    ServGoTinyASR: {
      supported(): boolean
      usePackagedAssets(): void
      prepare(): Promise<void>
      getLanguage(): 'ru' | 'en'
      setLanguage(language: 'ru' | 'en'): 'ru' | 'en'
      transcribe(audio: Blob, signal: AbortSignal, durationMs: number): Promise<{text: string; empty: boolean}>
    }
  }
}
