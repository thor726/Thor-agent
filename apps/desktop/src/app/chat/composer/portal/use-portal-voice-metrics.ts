/**
 * Voice adoption reporting for the redesign composer. The desktop metrics
 * contract does not carry the voice feature areas yet, so recording lands
 * with the metrics slice; the hook keeps its call site stable until then.
 */
export function usePortalVoiceMetrics(_options: { autoSpeak: boolean }): void {
  // Intentionally no recording yet (see above).
}
