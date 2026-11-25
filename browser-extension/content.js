(() => {
  if (globalThis.webmapObserver) return;
  globalThis.webmapObserver = true;
  const message = data => chrome.runtime.sendMessage(data).catch(() => null);
  const text = node => (node.getAttribute("aria-label") || node.textContent || "").trim().slice(0, 80);

  async function record(type, control, node) {
    const at = new Date().toISOString();
    const policy = (await message({type:"policy"}))?.value;
    if (!policy?.labels) return;
    const label = text(node);
    await message({ type, control, at, label: policy.labels.includes(label) ? label : null });
  }

  document.addEventListener("click", event => {
    if (!event.isTrusted || !(event.target instanceof Element)) return;
    const node = event.target.closest("button,a,[role=button],[role=tab]");
    if (!node) return;
    const control = node.getAttribute("role") === "tab" ? "tab" : node.matches("a") ? "link" : "button";
    void record("CLICK", control, node);
  }, true);

  let previous = new Set();
  let scheduled = false;
  function scan() {
    scheduled = false;
    const active = new Set(document.querySelectorAll("dialog[open],[role=dialog],[role=tabpanel]"));
    for (const node of active) {
      if (!node.getClientRects().length || node.closest('[hidden],[aria-hidden="true"]')) active.delete(node);
    }
    for (const node of active) {
      if (!previous.has(node)) void record("VIEW_CHANGE", node.matches("[role=tabpanel]") ? "tabpanel" : "dialog", node);
    }
    previous = active;
  }
  new MutationObserver(() => {
    if (!scheduled) {
      scheduled = true;
      requestAnimationFrame(scan);
    }
  }).observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter:["open","hidden","aria-hidden","class"] });
})();
