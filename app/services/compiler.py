"""Pure-Python HTML5 + CSS3 static compiler with strict XSS sanitization and SHA-256 integrity."""

from __future__ import annotations

import hashlib
import html
import re
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

import markdown as md_lib

from app.schemas import BuildRequestIn, CanvasBlockIn, StyleConfigIn

ENGINE_NAME = "python-html5"

# All 12 CMS font families mapped to safe, self-contained CSS stacks
FONT_FAMILY_MAP: dict[str, str] = {
    "inter": "'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
    "roboto": "'Roboto', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
    "open-sans": "'Open Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
    "lato": "'Lato', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
    "montserrat": "'Montserrat', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
    "poppins": "'Poppins', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
    "merriweather": "'Merriweather', Georgia, 'Times New Roman', serif",
    "playfair-display": "'Playfair Display', Georgia, 'Times New Roman', serif",
    "lora": "'Lora', Georgia, 'Times New Roman', serif",
    "source-serif-4": "'Source Serif 4', Georgia, 'Times New Roman', serif",
    "jetbrains-mono": "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
    "ibm-plex-mono": "'IBM Plex Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
}

ALLOWED_HTML_TAGS: frozenset[str] = frozenset(
    {
        "p",
        "br",
        "hr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "strong",
        "b",
        "em",
        "i",
        "u",
        "s",
        "del",
        "code",
        "pre",
        "blockquote",
        "ul",
        "ol",
        "li",
        "a",
        "img",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
        "span",
    }
)

VOID_HTML_TAGS: frozenset[str] = frozenset({"br", "hr", "img"})

DROP_CONTENT_TAGS: frozenset[str] = frozenset(
    {"script", "style", "iframe", "object", "embed", "svg", "math", "noscript", "template"}
)

SAFE_CODE_CLASS_RE = re.compile(r"^language-[a-zA-Z0-9_+-]{1,32}$")
SAFE_WIDTH_RE = re.compile(r"^(?:\d{1,4}(?:px|%)|100%|auto)$")


@dataclass(frozen=True)
class CompiledArtifact:
    """Result of compiling a document snapshot into static HTML5."""

    html_content: str
    sha256_hash: str
    byte_size: int
    build_duration_ms: float
    engine: str = ENGINE_NAME


def compute_sha256(html_content: str) -> tuple[str, int]:
    """Return (sha256_hex_digest, utf8_byte_size) for the given HTML string."""
    encoded = html_content.encode("utf-8")
    return hashlib.sha256(encoded).hexdigest(), len(encoded)


def sanitize_url(raw_url: str | None) -> str | None:
    """Allow only http(s), relative '/', or fragment '#' URLs; block javascript:/data:/vbscript:."""
    if not raw_url:
        return None
    cleaned = "".join(ch for ch in raw_url.strip() if ord(ch) >= 0x20)
    if not cleaned:
        return None
    if cleaned.startswith(("/", "#")):
        if cleaned.startswith("//"):
            return None
        return cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return cleaned
    return None


def _sanitize_width(raw_width: str | None) -> str | None:
    if not raw_width:
        return None
    val = raw_width.strip().lower()
    if val == "full":
        return "100%"
    if SAFE_WIDTH_RE.match(val):
        return val
    return None


class _SafeHTMLSanitizer(HTMLParser):
    """Strict allowlist HTML sanitizer for Markdown-rendered HTML fragments."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._drop_depth: int = 0
        self._open_tags: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in DROP_CONTENT_TAGS:
            self._drop_depth += 1
            return
        if self._drop_depth > 0 or tag_lower not in ALLOWED_HTML_TAGS:
            return

        safe_attrs: list[str] = []
        for attr_name, attr_val in attrs:
            name = attr_name.lower()
            if name.startswith("on") or attr_val is None:
                continue
            if tag_lower == "a":
                if name == "href":
                    safe_href = sanitize_url(attr_val)
                    if safe_href:
                        safe_attrs.append(f'href="{html.escape(safe_href, quote=True)}"')
                elif name == "title":
                    safe_attrs.append(f'title="{html.escape(attr_val, quote=True)}"')
            elif tag_lower == "img":
                if name == "src":
                    safe_src = sanitize_url(attr_val)
                    if safe_src:
                        safe_attrs.append(f'src="{html.escape(safe_src, quote=True)}"')
                elif name in {"alt", "title"}:
                    safe_attrs.append(f'{name}="{html.escape(attr_val, quote=True)}"')
            elif tag_lower == "code" and name == "class":
                classes = [c for c in attr_val.split() if SAFE_CODE_CLASS_RE.match(c)]
                if classes:
                    safe_attrs.append(f'class="{html.escape(" ".join(classes), quote=True)}"')

        if tag_lower == "a":
            safe_attrs.append('rel="noopener noreferrer"')

        attr_str = f" {' '.join(safe_attrs)}" if safe_attrs else ""
        if tag_lower in VOID_HTML_TAGS:
            self._parts.append(f"<{tag_lower}{attr_str}>")
        else:
            self._open_tags.append(tag_lower)
            self._parts.append(f"<{tag_lower}{attr_str}>")

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in DROP_CONTENT_TAGS:
            if self._drop_depth > 0:
                self._drop_depth -= 1
            return
        if self._drop_depth > 0 or tag_lower not in ALLOWED_HTML_TAGS or tag_lower in VOID_HTML_TAGS:
            return
        if tag_lower in self._open_tags:
            while self._open_tags:
                top = self._open_tags.pop()
                self._parts.append(f"</{top}>")
                if top == tag_lower:
                    break

    def handle_data(self, data: str) -> None:
        if self._drop_depth > 0:
            return
        self._parts.append(html.escape(data, quote=False))

    def get_html(self) -> str:
        while self._open_tags:
            self._parts.append(f"</{self._open_tags.pop()}>")
        return "".join(self._parts)


def sanitize_html_fragment(raw_html: str) -> str:
    """Strip unsafe tags, event handlers, and dangerous URLs from an HTML fragment."""
    sanitizer = _SafeHTMLSanitizer()
    sanitizer.feed(raw_html)
    sanitizer.close()
    return sanitizer.get_html()


def _resolve_font_stack(font_family: str) -> str:
    key = font_family.strip().lower().replace("_", "-").replace(" ", "-")
    return FONT_FAMILY_MAP.get(key, FONT_FAMILY_MAP["inter"])


def _render_block(block: CanvasBlockIn) -> str:
    align_class = f" align-{block.align}" if block.align else ""

    if block.type == "heading":
        level = block.level if block.level is not None else 2
        level = max(1, min(6, level))
        return f'<h{level} class="block-heading{align_class}">{html.escape(block.content)}</h{level}>'

    if block.type == "paragraph":
        text = html.escape(block.content).replace("\n", "<br>")
        return f'<p class="block-paragraph{align_class}">{text}</p>'

    if block.type == "code":
        lang_attr = ""
        if block.language:
            safe_lang = re.sub(r"[^a-zA-Z0-9_+-]", "", block.language)[:32]
            if safe_lang:
                lang_attr = f' class="language-{safe_lang}"'
        return (
            f'<pre class="block-code"><code{lang_attr}>'
            f"{html.escape(block.content)}</code></pre>"
        )

    if block.type == "quote":
        quote_html = html.escape(block.content).replace("\n", "<br>")
        caption_html = (
            f'<cite class="quote-caption">— {html.escape(block.caption)}</cite>'
            if block.caption
            else ""
        )
        return (
            f'<blockquote class="block-quote{align_class}">'
            f"<p>{quote_html}</p>{caption_html}</blockquote>"
        )

    if block.type == "list":
        items = block.items if block.items is not None else [
            line.strip() for line in block.content.splitlines() if line.strip()
        ]
        tag = "ol" if block.ordered else "ul"
        li_html = "".join(f"<li>{html.escape(str(item))}</li>" for item in items)
        return f'<{tag} class="block-list{align_class}">{li_html}</{tag}>'

    if block.type == "image":
        raw_src = block.src or block.content
        safe_src = sanitize_url(raw_src)
        safe_alt = html.escape(block.alt or "", quote=True)
        safe_width = _sanitize_width(block.width)
        style_attr = f' style="max-width: {safe_width};"' if safe_width else ""
        caption_html = (
            f"<figcaption>{html.escape(block.caption)}</figcaption>"
            if block.caption
            else ""
        )
        if not safe_src:
            return (
                f'<figure class="block-image block-image-blocked{align_class}">'
                f'<div class="image-placeholder">{safe_alt or "Image unavailable"}</div>'
                f"{caption_html}</figure>"
            )
        return (
            f'<figure class="block-image{align_class}">'
            f'<img src="{html.escape(safe_src, quote=True)}" alt="{safe_alt}" '
            f'loading="lazy"{style_attr}>'
            f"{caption_html}</figure>"
        )

    if block.type == "markdown":
        rendered = md_lib.markdown(
            block.content,
            extensions=["fenced_code", "tables", "nl2br"],
        )
        safe_md = sanitize_html_fragment(rendered)
        return f'<div class="block-markdown{align_class}">{safe_md}</div>'

    return ""


def _render_metadata(metadata_values: dict[str, Any]) -> str:
    if not metadata_values:
        return ""
    items: list[str] = []
    for key, value in metadata_values.items():
        if value is None or value == "":
            continue
        k = html.escape(str(key))
        v = html.escape(str(value))
        items.append(
            f'<div class="meta-item"><dt>{k}</dt><dd>{v}</dd></div>'
        )
    if not items:
        return ""
    return f'<dl class="doc-metadata">{"".join(items)}</dl>'


def _build_css(style: StyleConfigIn) -> str:
    font_stack = _resolve_font_stack(style.font_family)
    font_size = style.font_size_px
    text_align = style.text_align

    return f""":root {{
  --bg: #f8fafc;
  --surface: #ffffff;
  --text: #0f172a;
  --muted: #475569;
  --border: #e2e8f0;
  --accent: #2563eb;
  --code-bg: #0f172a;
  --code-fg: #f8fafc;
}}
* {{ box-sizing: border-box; }}
html, body {{
  margin: 0;
  padding: 0;
  background: var(--bg);
  color: var(--text);
  font-family: {font_stack};
  font-size: {font_size}px;
  line-height: 1.7;
  -webkit-font-smoothing: antialiased;
}}
.page-shell {{
  max-width: 820px;
  margin: 2.5rem auto;
  padding: 2.5rem 2.75rem;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: 0 8px 30px rgba(15, 23, 42, 0.05);
  text-align: {text_align};
}}
.doc-header {{
  border-bottom: 1px solid var(--border);
  padding-bottom: 1.25rem;
  margin-bottom: 1.75rem;
}}
.doc-title {{
  margin: 0 0 0.75rem 0;
  font-size: 2rem;
  line-height: 1.25;
  letter-spacing: -0.02em;
}}
.doc-metadata {{
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1.5rem;
  margin: 0;
  font-size: 0.875rem;
  color: var(--muted);
}}
.meta-item {{ display: inline-flex; gap: 0.35rem; }}
.meta-item dt {{ font-weight: 600; }}
.meta-item dt::after {{ content: ":"; }}
.meta-item dd {{ margin: 0; }}
.doc-body > * + * {{ margin-top: 1.25rem; }}
.align-left {{ text-align: left; }}
.align-center {{ text-align: center; }}
.align-right {{ text-align: right; }}
.block-heading {{ margin: 1.5rem 0 0.5rem 0; line-height: 1.3; }}
.block-paragraph {{ margin: 0; }}
.block-code {{
  margin: 1.25rem 0;
  padding: 1rem 1.25rem;
  background: var(--code-bg);
  color: var(--code-fg);
  border-radius: 10px;
  overflow-x: auto;
  text-align: left;
  font-family: 'IBM Plex Mono', 'JetBrains Mono', ui-monospace, monospace;
  font-size: 0.9em;
}}
.block-markdown code {{
  background: #f1f5f9;
  padding: 0.15rem 0.35rem;
  border-radius: 4px;
  font-family: 'IBM Plex Mono', 'JetBrains Mono', ui-monospace, monospace;
  font-size: 0.9em;
}}
.block-markdown pre code {{ background: transparent; padding: 0; }}
.block-quote {{
  margin: 1.25rem 0;
  padding: 0.85rem 1.25rem;
  border-left: 4px solid var(--accent);
  background: #f1f5f9;
  border-radius: 0 8px 8px 0;
  color: var(--muted);
}}
.block-quote p {{ margin: 0; }}
.quote-caption {{ display: block; margin-top: 0.5rem; font-size: 0.875rem; font-style: normal; }}
.block-list {{ padding-left: 1.5rem; text-align: left; }}
.block-image {{ margin: 1.5rem 0; }}
.block-image img {{
  max-width: 100%;
  height: auto;
  border-radius: 10px;
  border: 1px solid var(--border);
}}
.block-image figcaption {{
  margin-top: 0.5rem;
  font-size: 0.85rem;
  color: var(--muted);
}}
.image-placeholder {{
  padding: 1.5rem;
  border: 1px dashed var(--border);
  border-radius: 8px;
  color: var(--muted);
  font-size: 0.9rem;
}}
.block-markdown table {{
  width: 100%;
  border-collapse: collapse;
  margin: 1rem 0;
}}
.block-markdown th, .block-markdown td {{
  border: 1px solid var(--border);
  padding: 0.5rem 0.75rem;
  text-align: left;
}}
.doc-footer {{
  margin-top: 2.5rem;
  padding-top: 1rem;
  border-top: 1px solid var(--border);
  font-size: 0.8rem;
  color: var(--muted);
}}
@media (max-width: 640px) {{
  .page-shell {{
    margin: 0.75rem;
    padding: 1.25rem;
    border-radius: 10px;
  }}
  .doc-title {{ font-size: 1.5rem; }}
}}"""


def compile_snapshot(payload: BuildRequestIn | dict[str, Any]) -> CompiledArtifact:
    """Compile a validated BuildRequestIn into a self-contained HTML5 document."""
    start = time.perf_counter()
    doc = (
        payload
        if isinstance(payload, BuildRequestIn)
        else BuildRequestIn.model_validate(payload)
    )

    safe_title = html.escape(doc.title)
    safe_slug = html.escape(doc.slug, quote=True)
    safe_template = html.escape(doc.frozen_template or "default", quote=True)
    css = _build_css(doc.style_config)
    metadata_html = _render_metadata(doc.metadata_values)
    blocks_html = "\n      ".join(_render_block(block) for block in doc.canvas_blocks)

    html_doc = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="generator" content="{ENGINE_NAME}">
  <meta name="cms-document-id" content="{html.escape(doc.document_id, quote=True)}">
  <meta name="cms-slug" content="{safe_slug}">
  <meta name="cms-template" content="{safe_template}">
  <title>{safe_title}</title>
  <style>
{css}
  </style>
</head>
<body>
  <main class="page-shell">
    <header class="doc-header">
      <h1 class="doc-title">{safe_title}</h1>
      {metadata_html}
    </header>
    <article class="doc-body">
      {blocks_html}
    </article>
    <footer class="doc-footer">
      Generado estáticamente por cms-static-generator ({ENGINE_NAME}).
    </footer>
  </main>
</body>
</html>
"""

    sha256_hash, byte_size = compute_sha256(html_doc)
    duration_ms = round((time.perf_counter() - start) * 1000.0, 2)

    return CompiledArtifact(
        html_content=html_doc,
        sha256_hash=sha256_hash,
        byte_size=byte_size,
        build_duration_ms=duration_ms,
        engine=ENGINE_NAME,
    )


def render_not_found_html(slug: str) -> str:
    """Render a clean static HTML5 404 page for unknown slugs."""
    safe_slug = html.escape(slug)
    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>404 — Página no encontrada</title>
  <style>
    body {{
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      background: #f8fafc;
      color: #0f172a;
    }}
    .card {{
      max-width: 480px;
      padding: 2rem;
      background: #fff;
      border: 1px solid #e2e8f0;
      border-radius: 12px;
      text-align: center;
    }}
    h1 {{ margin: 0 0 0.5rem 0; font-size: 2rem; }}
    p {{ margin: 0; color: #475569; }}
    code {{ background: #f1f5f9; padding: 0.15rem 0.4rem; border-radius: 4px; }}
  </style>
</head>
<body>
  <main class="card">
    <h1>404</h1>
    <p>No existe una página estática compilada para <code>{safe_slug}</code>.</p>
  </main>
</body>
</html>
"""
