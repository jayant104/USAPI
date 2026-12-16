"""Semantic DOM & Accessibility Tree extractor for fast screenshot-free AI browsing."""

from __future__ import annotations

from typing import Any

from playwright.async_api import Page

_INTERACTIVE_SCRIPT = """
() => {
  const selectors = 'a[href], button, input, select, textarea, [role="button"], [role="link"], [role="textbox"]';
  const nodes = Array.from(document.querySelectorAll(selectors));
  const items = [];
  let idx = 1;

  for (const el of nodes) {
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) continue;

    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute('role') || tag;
    const label = (
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.innerText ||
      el.getAttribute('name') ||
      el.getAttribute('value') ||
      ''
    ).trim().replace(/\\s+/g, ' ').slice(0, 80);

    let selector = tag;
    if (el.id) {
      selector = `#${CSS.escape(el.id)}`;
    } else if (el.getAttribute('data-testid')) {
      selector = `[data-testid="${el.getAttribute('data-testid')}"]`;
    } else if (el.getAttribute('name')) {
      selector = `${tag}[name="${el.getAttribute('name')}"]`;
    }

    items.push({
      id: `e${idx++}`,
      tag,
      role,
      type: el.getAttribute('type') || null,
      name: label,
      href: tag === 'a' ? el.getAttribute('href') : null,
      selector,
    });
    if (items.length >= 120) break;
  }

  const activeDialogs = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"], ytcp-auth-confirmation-dialog'))
    .filter((d) => {
      const r = d.getBoundingClientRect();
      return r.width > 0 && r.height > 0;
    })
    .slice(0, 5)
    .map((d) => (d.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 200));

  const iframes = Array.from(document.querySelectorAll('iframe[src]'))
    .map((f) => f.getAttribute('src') || '')
    .filter(Boolean)
    .slice(0, 15);

  return {
    title: document.title,
    url: window.location.href,
    element_count: items.length,
    elements: items,
    active_dialogs: activeDialogs,
    iframes,
    signals: {
      has_password: items.some((i) => i.type === 'password'),
      has_otp: items.some((i) => (i.name || '').toLowerCase().includes('otp') || (i.selector || '').toLowerCase().includes('otp')),
      has_dialogs: activeDialogs.length > 0,
    },
  };
}
"""


async def extract_semantic_map(page: Page) -> dict[str, Any]:
    """Return compact interactive elements + accessibility summary for a page."""
    dom_map: dict[str, Any] = await page.evaluate(_INTERACTIVE_SCRIPT)
    return dom_map
