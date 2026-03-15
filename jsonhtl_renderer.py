"""
Shared JSONHTL-to-HTML renderer.

Override render_link_href() for different link targets:
  - Static HTML output: append '.html' to internal links (default)
  - Notes browser: return 'navigate://<key>' for internal links
"""

import re
import html as _html


class JSONHTLRenderer:

    # ------------------------------------------------------------------
    # Override point
    # ------------------------------------------------------------------

    def render_link_href(self, href):
        """Transform an internal link href into an HTML href.

        External links (http/https) are returned unchanged.
        Default: append '.html' for use in static file output.
        """
        if href.startswith('http://') or href.startswith('https://'):
            return href
        return href + '.html'

    # ------------------------------------------------------------------
    # Escaping / markdown inline
    # ------------------------------------------------------------------

    def escape(self, text):
        return _html.escape(str(text), quote=True)

    def render_markdown_inline(self, text):
        """Apply **bold**, *italic*, `code` markdown to an already-escaped string."""
        escaped = self.escape(text)
        escaped = re.sub(r'`([^`]+)`', r'<code>\1</code>', escaped)
        escaped = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', escaped)
        escaped = re.sub(r'(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)', r'<i>\1</i>', escaped)
        return escaped

    # ------------------------------------------------------------------
    # Inline elements
    # ------------------------------------------------------------------

    def render_inline(self, elem):
        if isinstance(elem, str):
            return self.render_markdown_inline(elem)
        if not isinstance(elem, dict):
            return ''
        if 'link' in elem:
            return self.render_link(elem['link'])
        if 'code' in elem:
            return f'<code>{self.escape(elem["code"])}</code>'
        # Direct link shorthand: {'href': ..., 'text': ...}
        if 'href' in elem:
            return self.render_link(elem)
        return ''

    def render_link(self, link):
        if not isinstance(link, dict):
            href = self.render_link_href(str(link))
            return f'<a href="{self.escape(href)}">{self.escape(str(link))}</a>'
        href = link.get('href', '')
        text = link.get('text', href)
        resolved = self.render_link_href(href)
        return f'<a href="{self.escape(resolved)}">{self.escape(text)}</a>'

    def render_inline_list(self, items):
        return ''.join(self.render_inline(i) for i in items)

    # ------------------------------------------------------------------
    # Block elements
    # ------------------------------------------------------------------

    def render_para(self, para):
        if isinstance(para, list):
            return f'<p>{self.render_inline_list(para)}</p>'
        return f'<p>{self.render_markdown_inline(str(para))}</p>'

    def render_heading(self, heading):
        if isinstance(heading, dict):
            level = min(max(int(heading.get('level', 2)), 1), 6)
            text = self.escape(heading.get('text', ''))
            return f'<h{level}>{text}</h{level}>'
        return f'<h2>{self.escape(str(heading))}</h2>'

    def render_codeblock(self, codeblock):
        if isinstance(codeblock, dict):
            lang = str(codeblock.get('lang', codeblock.get('language', '')))
            body = self.escape(codeblock.get('body', codeblock.get('text', '')))
            class_attr = f' class="language-{self.escape(lang)}"' if lang else ''
            return f'<pre><code{class_attr}>{body}</code></pre>'
        return f'<pre><code>{self.escape(str(codeblock))}</code></pre>'

    def render_table(self, table):
        if not isinstance(table, dict):
            return f'<p>{self.escape(str(table))}</p>'
        columns = table.get('columns', [])
        rows = table.get('rows', [])
        parts = ['<table>']
        if columns:
            parts.append('<tr>')
            for col in columns:
                parts.append(f'<th>{self.render_markdown_inline(str(col))}</th>')
            parts.append('</tr>')
        for row in rows:
            parts.append('<tr>')
            cells = row if isinstance(row, list) else [row]
            for cell in cells:
                parts.append(f'<td>{self.render_markdown_inline(str(cell))}</td>')
            parts.append('</tr>')
        parts.append('</table>')
        return '\n'.join(parts)

    def render_list(self, lst):
        if not isinstance(lst, dict):
            return f'<p>{self.escape(str(lst))}</p>'
        label = lst.get('label')
        ordered = lst.get('ordered', False)
        items = lst.get('items', [])
        tag = 'ol' if ordered else 'ul'
        parts = []
        if label:
            parts.append(f'<p><strong>{self.escape(label)}:</strong></p>')
        parts.append(f'<{tag}>')
        for item in items:
            parts.append(self._render_list_item(item))
        parts.append(f'</{tag}>')
        return '\n'.join(parts)

    def _render_list_item(self, item):
        if isinstance(item, str):
            return f'<li>{self.render_markdown_inline(item)}</li>'
        if isinstance(item, list):
            return f'<li>{self.render_inline_list(item)}</li>'
        if isinstance(item, dict):
            pairs = []
            for k, v in item.items():
                v_str = str(v)
                # Auto-link values that look like internal note paths
                if isinstance(v, str) and '/' in v and ' ' not in v and not v.startswith('http'):
                    v_html = self.render_link({'href': v, 'text': v_str})
                else:
                    v_html = self.escape(v_str)
                pairs.append(f'<strong>{self.escape(k)}:</strong> {v_html}')
            return '<li>' + ' &nbsp; '.join(pairs) + '</li>'
        return f'<li>{self.escape(str(item))}</li>'

    def render_block(self, block):
        if not isinstance(block, dict) or len(block) != 1:
            return ''
        key, value = next(iter(block.items()))
        if key == 'para':
            return self.render_para(value)
        if key == 'heading':
            return self.render_heading(value)
        if key == 'codeblock':
            return self.render_codeblock(value)
        if key == 'table':
            return self.render_table(value)
        if key == 'list':
            return self.render_list(value)
        return ''

    def render_blocks(self, blocks):
        if isinstance(blocks, str):
            blocks = [{'para': [blocks]}]
        return '\n'.join(self.render_block(b) for b in blocks if isinstance(b, dict))
