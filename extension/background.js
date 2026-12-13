// USAPI Background Service Worker — Network API Recorder & Session Packager

const STATIC_EXT_RE = /\.(css|js|mjs|png|jpe?g|gif|svg|webp|ico|woff2?|ttf|eot|map)(\?|$)/i;
const NOISE_HOST_RE = /(google-analytics\.com|googletagmanager\.com|doubleclick\.net|facebook\.net|hotjar\.com|sentry\.io|play\.google\.com)/i;
const NOISE_PATH_RE = /(log204|gen_204|\/maps\/vt|vt\/pb|vt\/stream|pinlet|passiveassist|survey\/event|cleardot|metrics)/i;

// tabId -> { recording: boolean, domain: string, calls: Map<string, object> }
const tabState = new Map();

function getTabState(tabId) {
  if (!tabState.has(tabId)) {
    tabState.set(tabId, { recording: false, domain: "", calls: new Map() });
  }
  return tabState.get(tabId);
}

function shouldCapture(url) {
  if (!url || (!url.startsWith("http://") && !url.startsWith("https://"))) return false;
  if (STATIC_EXT_RE.test(url)) return false;
  if (NOISE_PATH_RE.test(url)) return false;
  try {
    const parsed = new URL(url);
    if (NOISE_HOST_RE.test(parsed.hostname)) return false;
  } catch {
    return false;
  }
  return true;
}

function endpointSignature(method, rawUrl) {
  try {
    const u = new URL(rawUrl);
    return `${method.toUpperCase()} ${u.origin}${u.pathname}`;
  } catch {
    return `${method.toUpperCase()} ${rawUrl}`;
  }
}

chrome.webRequest.onBeforeRequest.addListener(
  (details) => {
    if (details.tabId < 0) return;
    if (details.type !== "xmlhttprequest" && details.type !== "fetch") return;
    const state = getTabState(details.tabId);
    if (!state.recording || !shouldCapture(details.url)) return;

    const sig = endpointSignature(details.method, details.url);
    const parsed = new URL(details.url);
    const queryParams = {};
    for (const [k, v] of parsed.searchParams.entries()) {
      queryParams[k] = v;
    }

    let requestBody = null;
    if (details.requestBody?.raw?.[0]?.bytes) {
      try {
        const text = new TextDecoder().decode(details.requestBody.raw[0].bytes);
        requestBody = JSON.parse(text);
      } catch {
        requestBody = null;
      }
    } else if (details.requestBody?.formData) {
      requestBody = details.requestBody.formData;
    }

    const existing = state.calls.get(sig) || {
      method: details.method.toUpperCase(),
      url: `${parsed.origin}${parsed.pathname}`,
      query_params: queryParams,
      request_body: requestBody,
      headers: {},
      sample_status: null,
      sample_response: null,
      hit_count: 0,
    };
    existing.hit_count += 1;
    if (Object.keys(queryParams).length > 0) existing.query_params = queryParams;
    if (requestBody !== null) existing.request_body = requestBody;
    state.calls.set(sig, existing);
  },
  { urls: ["<all_urls>"] },
  ["requestBody"]
);

chrome.webRequest.onBeforeSendHeaders.addListener(
  (details) => {
    if (details.tabId < 0) return;
    if (details.type !== "xmlhttprequest" && details.type !== "fetch") return;
    const state = getTabState(details.tabId);
    if (!state.recording || !shouldCapture(details.url)) return;

    const sig = endpointSignature(details.method, details.url);
    const existing = state.calls.get(sig);
    if (!existing) return;

    const safeHeaders = {};
    for (const h of details.requestHeaders || []) {
      const name = h.name.toLowerCase();
      if (["accept", "content-type", "x-requested-with", "authorization"].includes(name)) {
        safeHeaders[h.name] = h.value || "";
      }
    }
    existing.headers = safeHeaders;
  },
  { urls: ["<all_urls>"] },
  ["requestHeaders"]
);

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    if (msg.type === "USAPI_PAGE_API_SAMPLE" && sender.tab?.id >= 0) {
      const state = getTabState(sender.tab.id);
      if (!state.recording || !shouldCapture(msg.url)) return;
      const sig = endpointSignature(msg.method || "GET", msg.url);
      const existing = state.calls.get(sig);
      if (existing) {
        existing.sample_status = msg.status;
        existing.sample_response = msg.sample;
      }
      return;
    }

    if (msg.type === "USAPI_GET_STATUS") {
      const state = getTabState(msg.tabId);
      sendResponse({
        recording: state.recording,
        apiCount: state.calls.size,
        apis: Array.from(state.calls.values()),
      });
      return;
    }

    if (msg.type === "USAPI_START_RECORDING") {
      const state = getTabState(msg.tabId);
      state.recording = true;
      state.domain = msg.domain || "";
      try {
        await chrome.tabs.sendMessage(msg.tabId, { type: "USAPI_INJECT_HOOK" });
      } catch {
        // Content script may not be ready on restricted pages
      }
      sendResponse({ ok: true, recording: true });
      return;
    }

    if (msg.type === "USAPI_STOP_RECORDING") {
      const state = getTabState(msg.tabId);
      state.recording = false;
      sendResponse({ ok: true, recording: false, apiCount: state.calls.size });
      return;
    }

    if (msg.type === "USAPI_CLEAR_RECORDING") {
      const state = getTabState(msg.tabId);
      state.calls.clear();
      sendResponse({ ok: true, apiCount: 0 });
      return;
    }

    if (msg.type === "USAPI_BUILD_PACKAGE") {
      const tab = await chrome.tabs.get(msg.tabId);
      const parsed = new URL(tab.url);
      const cookies = await chrome.cookies.getAll({ url: tab.url });
      let domSnapshot = {
        local_storage: {},
        session_storage: {},
        user_agent: navigator.userAgent,
        semantic_map: { title: tab.title || "", url: tab.url, element_count: 0, elements: [] },
      };
      try {
        domSnapshot = await chrome.tabs.sendMessage(msg.tabId, { type: "USAPI_EXTRACT_PAGE" });
      } catch {
        // Fallback if content script unavailable
      }

      const state = getTabState(msg.tabId);
      const payload = {
        website: {
          name: tab.title || parsed.hostname,
          base_url: `${parsed.protocol}//${parsed.host}`,
          domain: parsed.hostname,
        },
        session: {
          label: "chrome-extension",
          auth_method: "extension_import",
          user_agent: domSnapshot.user_agent,
          cookies: cookies.map((c) => ({
            name: c.name,
            value: c.value,
            domain: c.domain,
            path: c.path,
            httpOnly: c.httpOnly,
            secure: c.secure,
            sameSite: c.sameSite === "no_restriction" ? "None" : c.sameSite === "strict" ? "Strict" : "Lax",
            expires: c.expirationDate || null,
          })),
          local_storage: domSnapshot.local_storage || {},
          session_storage: domSnapshot.session_storage || {},
        },
        discovered_apis: Array.from(state.calls.values()),
        semantic_map: domSnapshot.semantic_map,
        page_snapshot: domSnapshot.page_snapshot || {},
      };
      sendResponse({ ok: true, payload });
    }
  })();
  return true;
});
