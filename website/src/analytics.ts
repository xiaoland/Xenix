/**
 * Counterscale counts pages only. Clicks on [data-track] are recorded as pages of a separate site, "<host>-clicks",
 * so they never add to the real visits. Links are not intercepted, so a slow service cannot hold back a download.
 */
export function trackClicks() {
  document.addEventListener("click", (event) => {
    const source = (event.target as Element).closest<HTMLElement>("[data-track]");
    const script = document.querySelector<HTMLScriptElement>("#counterscale-script");
    if (!source || !script) return;
    const details = Object.entries(source.dataset).filter(([key]) => key.startsWith("track")).map(([, value]) => value);
    const query = new URLSearchParams({ sid: script.dataset.siteId + "-clicks", h: location.hostname, p: "/" + details.join("/"), r: location.pathname, ht: "1" });
    void fetch(new URL("collect", script.src) + "?" + query, { mode: "no-cors", keepalive: true }).catch(() => {});
  }, { capture: true });
}
