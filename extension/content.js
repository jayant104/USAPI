// USAPI Content Script — Extracts storage, semantic DOM map, and hooks fetch/XHR samples

function extractSemanticMap() {
  const selectors =
    'a[href], button, input, select, textarea, [role="button"], [role="link"], [role="textbox"]';
  const nodes = Array.from(document.querySelectorAll(selectors));
  const elements = [];
  let idx = 1;

  for (const el of nodes) {
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) continue;

    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute("role") || tag;
    const label = (
      el.getAttribute("aria-label") ||
      el.getAttribute("placeholder") ||
      el.innerText ||
      el.getAttribute("name") ||
      el.getAttribute("value") ||
      ""
    )
      .trim()
      .replace(/\s+/g, " ")
      .slice(0, 80);

    let selector = tag;
    if (el.id) {
      selector = `#${CSS.escape(el.id)}`;
    } else if (el.getAttribute("data-testid")) {
      selector = `[data-testid="${el.getAttribute("data-testid")}"]`;
    } else if (el.getAttribute("name")) {
      selector = `${tag}[name="${el.getAttribute("name")}"]`;
    }

    elements.push({
      id: `e${idx++}`,
      tag,
      role,
      type: el.getAttribute("type") || null,
      name: label,
      href: tag === "a" ? el.getAttribute("href") : null,
      selector,
    });
    if (elements.length >= 120) break;
  }

  return {
    title: document.title,
    url: window.location.href,
    element_count: elements.length,
    elements,
  };
}

function readStorage(storageObj) {
  const out = {};
  try {
    for (let i = 0; i < storageObj.length; i++) {
      const k = storageObj.key(i);
      if (k !== null) out[k] = String(storageObj.getItem(k) || "").slice(0, 4000);
    }
  } catch {
    // Storage access blocked
  }
  return out;
}

function injectPageFetchHook() {
  if (window.__usapiHooked) return;
  window.__usapiHooked = true;

  const script = document.createElement("script");
  script.textContent = `
    (() => {
      if (window.__usapiFetchPatched) return;
      window.__usapiFetchPatched = true;
      const origFetch = window.fetch;
      window.fetch = async function(...args) {
        const res = await origFetch.apply(this, args);
        try {
          const clone = res.clone();
          const url = typeof args[0] === 'string' ? args[0] : (args[0]?.url || '');
          const method = (args[1]?.method || args[0]?.method || 'GET').toUpperCase();
          const ct = clone.headers.get('content-type') || '';
          if (ct.includes('application/json')) {
            const data = await clone.json();
            window.postMessage({ source: 'USAPI_HOOK', url, method, status: res.status, sample: data }, '*');
          }
        } catch {}
        return res;
      };
    })();
  `;
  (document.head || document.documentElement).appendChild(script);
  script.remove();
}

window.addEventListener("message", (event) => {
  if (event.source !== window || event.data?.source !== "USAPI_HOOK") return;
  chrome.runtime.sendMessage({
    type: "USAPI_PAGE_API_SAMPLE",
    url: event.data.url,
    method: event.data.method,
    status: event.data.status,
    sample: event.data.sample,
  });
});

function extractPageSnapshot() {
  const text = (document.body ? document.body.innerText : "").replace(/\s+\n/g, "\n").trim();
  const emails = Array.from(new Set(text.match(/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/g) || []));
  const phones = Array.from(
    new Set(
      (text.match(/(?:\+?\d{1,3}[\s-]?)?(?:\(\d{2,5}\)|\d{2,5})[\s-]?\d{3,5}[\s-]?\d{3,5}/g) || []).filter(
        (p) => p.replace(/\D/g, "").length >= 8 && p.replace(/\D/g, "").length <= 13
      )
    )
  );
  return {
    title: document.title,
    url: window.location.href,
    emails: emails.slice(0, 100),
    phones: phones.slice(0, 100),
    text: text.slice(0, 30000),
  };
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === "USAPI_INJECT_HOOK") {
    injectPageFetchHook();
    sendResponse({ ok: true });
    return true;
  }
  if (msg.type === "USAPI_EXTRACT_PAGE") {
    sendResponse({
      local_storage: readStorage(window.localStorage),
      session_storage: readStorage(window.sessionStorage),
      user_agent: navigator.userAgent,
      semantic_map: extractSemanticMap(),
      page_snapshot: extractPageSnapshot(),
    });
    return true;
  }
});
