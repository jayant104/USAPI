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

  return {
    title: document.title,
    url: window.location.href,
    element_count: items.length,
    elements: items,
  };
}
"""


async def extract_semantic_map(page: Page) -> dict[str, Any]:
    """Return compact interactive elements + accessibility summary for a page."""
    dom_map: dict[str, Any] = await page.evaluate(_INTERACTIVE_SCRIPT)
    return dom_map
