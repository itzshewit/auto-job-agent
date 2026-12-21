"""DOM form field extraction for job application pages.

Extracts input/textarea/select/radio/checkbox/file fields and ARIA comboboxes,
associating each with its label, aria-label, or nearest preceding text.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Page

log = logging.getLogger(__name__)


@dataclass
class FormFieldInfo:
    field_id: str
    label: str
    field_type: str  # text|email|tel|url|textarea|select|radio|checkbox|file|combobox|date
    options: list[str] = field(default_factory=list)
    required: bool = False
    selector: str = ""
    name: str = ""
    current_value: str = ""


_EXTRACT_JS = r"""
() => {
  const out = [];
  const norm = s => (s || '').replace(/\s+/g, ' ').trim();

  function labelFor(el) {
    // 1. aria-label / aria-labelledby
    const al = el.getAttribute('aria-label');
    if (al) return norm(al);
    const lb = el.getAttribute('aria-labelledby');
    if (lb) {
      const ref = document.getElementById(lb);
      if (ref) return norm(ref.innerText || ref.textContent);
    }
    // 2. associated <label for=id>
    if (el.id) {
      const lab = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lab) return norm(lab.innerText || lab.textContent);
    }
    // 3. wrapping label
    const wrap = el.closest('label');
    if (wrap) return norm(wrap.innerText || wrap.textContent);
    // 4. parent container's first label-ish text
    let p = el.closest('div,fieldset,li,td');
    if (p) {
      const l = p.querySelector('label, legend, [class*="label"], [class*="Label"]');
      if (l) return norm(l.innerText || l.textContent);
    }
    // 5. preceding text node
    let n = el.previousElementSibling;
    while (n && !norm(n.innerText || n.textContent)) n = n.previousElementSibling;
    if (n) return norm(n.innerText || n.textContent).slice(0, 120);
    // 6. name/placeholder fallback
    return norm(el.getAttribute('name') || el.getAttribute('placeholder') || '');
  }

  function optionsFor(sel) {
    return Array.from(sel.options).map(o => norm(o.text)).filter(Boolean);
  }

  let idx = 0;
  // native inputs / textareas / selects / file inputs
  const els = document.querySelectorAll('input, textarea, select');
  for (const el of els) {
    const type = (el.type || el.tagName.toLowerCase());
    if (['hidden','submit','button','reset','image'].includes(type)) continue;
    if (el.disabled) continue;
    let ftype = type;
    if (el.tagName === 'TEXTAREA') ftype = 'textarea';
    if (el.tagName === 'SELECT') { ftype = 'select'; }
    if (type === 'radio' || type === 'checkbox') {
      // group radio/checkbox by name -> single logical field
      const key = 'grp_' + (el.name || idx);
      const existing = out.find(f => f.field_id === key);
      const opt = norm(el.closest('label') ? el.closest('label').innerText : (el.value || ''));
      if (existing) { if (opt) existing.options.push(opt); continue; }
      out.push({
        field_id: key, label: labelFor(el), field_type: type,
        options: opt ? [opt] : [], required: el.required || el.getAttribute('aria-required') === 'true',
        selector: '', name: el.name || '', current_value: el.checked ? opt : ''
      });
      idx++; continue;
    }
    out.push({
      field_id: el.id || el.name || ('f' + idx),
      label: labelFor(el), field_type: ftype,
      options: ftype === 'select' ? optionsFor(el) : [],
      required: el.required || el.getAttribute('aria-required') === 'true',
      selector: '', name: el.name || '', current_value: el.value || ''
    });
    idx++;
  }

  // ARIA comboboxes (React-Select style custom dropdowns)
  const combos = document.querySelectorAll('[role="combobox"], [aria-haspopup="listbox"]');
  for (const el of combos) {
    const id = el.id || ('combo_' + idx);
    if (out.find(f => f.field_id === id)) continue;
    out.push({
      field_id: id, label: labelFor(el), field_type: 'combobox',
      options: [], required: el.getAttribute('aria-required') === 'true',
      selector: '', name: el.getAttribute('name') || '', current_value: el.value || ''
    });
    idx++;
  }
  return out;
}
"""


async def extract_form_fields(page: Page) -> list[FormFieldInfo]:
    """Run DOM extraction in page context; returns normalized field list."""
    raw: list[dict[str, Any]] = await page.evaluate(_EXTRACT_JS)
    fields: list[FormFieldInfo] = []
    for i, item in enumerate(raw):
        fid = item.get("field_id") or f"field_{i}"
        ftype = item.get("field_type") or "text"
        # normalize types
        if ftype in ("email", "tel", "url", "number", "date", "file", "password"):
            pass
        elif ftype == "search":
            ftype = "text"
        fields.append(
            FormFieldInfo(
                field_id=str(fid),
                label=item.get("label") or "",
                field_type=ftype,
                options=item.get("options") or [],
                required=bool(item.get("required")),
                name=item.get("name") or "",
                current_value=item.get("current_value") or "",
            )
        )
    log.info("Extracted %d form fields", len(fields))
    return fields


def fields_to_llm_schema(fields: list[FormFieldInfo]) -> list[dict[str, Any]]:
    """Convert to the dict shape consumed by LLMClient.answer_form_fields."""
    return [
        {
            "field_id": f.field_id,
            "label": f.label or f.name or f.field_id,
            "field_type": f.field_type,
            "options": f.options,
            "required": f.required,
        }
        for f in fields
    ]
