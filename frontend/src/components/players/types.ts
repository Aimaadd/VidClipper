export interface PlayerHandle {
  /** Current playhead position in seconds. */
  getCurrentTime(): number;
  seekTo(seconds: number): void;
}
