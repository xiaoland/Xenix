declare global {
  interface Window { umami?: { track(name: string, data?: Record<string, string>): unknown } }
}

/**
 * Reports clicks on [data-track] with its data-track-* details. Umami's own data-umami-event holds back
 * the link until its request settles, which could stall a download, so these clicks are never intercepted.
 */
export function trackClicks() {
  document.addEventListener("click", (event) => {
    const source = (event.target as Element).closest<HTMLElement>("[data-track]");
    if (!source) return;
    const { track, ...rest } = source.dataset;
    const details = Object.entries(rest).filter(([key]) => key.startsWith("track"))
      .map(([key, value]) => [key.slice(5).toLowerCase(), value!]);
    try {
      void Promise.resolve(window.umami?.track(track!, Object.fromEntries(details))).catch(() => {});
    } catch { /* Statistics must not affect the page. */ }
  }, { capture: true });
}
