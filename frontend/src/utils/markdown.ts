import MarkdownIt from 'markdown-it'

/**
 * 旁证报告与评测报告正文的 Markdown 渲染器。
 *
 * - `html: false`：严格转义原始 HTML，杜绝 XSS；
 * - 正文统一 ≥13px、等宽代码 12px，围栏代码块使用主题安全凹槽底（`bg-surface-sunken text-ink`），
 *   彻底避免 `bg-slate-900` 在深色主题下反转为刺眼纯白框。
 */

const HEADING_CLASSES: Record<string, string> = {
  h1: 'mt-5 mb-2.5 text-[16px] font-semibold text-ink',
  h2: 'mt-4 mb-2 text-[14.5px] font-semibold text-ink',
  h3: 'mt-3.5 mb-1.5 text-[13.5px] font-semibold text-ink',
  h4: 'mt-3 mb-1 text-[13px] font-semibold text-slate-700',
}

const markdown = new MarkdownIt({ html: false, linkify: true, breaks: false })

markdown.renderer.rules.heading_open = (tokens, index, options, _env, self) => {
  const token = tokens[index]
  const classes = HEADING_CLASSES[token.tag]
  if (classes) token.attrSet('class', classes)
  return self.renderToken(tokens, index, options)
}

const BLOCK_CLASSES: Record<string, string> = {
  paragraph_open: 'my-2 text-[13px] leading-relaxed text-slate-700',
  bullet_list_open: 'my-2 list-disc pl-5 text-[13px] leading-relaxed text-slate-700',
  ordered_list_open: 'my-2 list-decimal pl-5 text-[13px] leading-relaxed text-slate-700',
  list_item_open: 'my-0.5',
  blockquote_open: 'my-2.5 border-l-2 border-accent/60 pl-3 text-[13px] text-muted',
  table_open: 'my-3 w-full border-collapse text-[13px] tabular-nums',
  thead_open: 'bg-surface-muted',
  th_open: 'border border-line px-2.5 py-1.5 text-left text-[12px] font-semibold text-muted',
  td_open: 'border border-line px-2.5 py-1.5 align-top text-ink',
  hr: 'my-4 border-0 border-t border-line',
}

for (const [rule, classes] of Object.entries(BLOCK_CLASSES)) {
  if (rule === 'hr') continue
  markdown.renderer.rules[rule] = (tokens, index, options, _env, self) => {
    tokens[index].attrSet('class', classes)
    return self.renderToken(tokens, index, options)
  }
}

markdown.renderer.rules.hr = () => '<hr class="my-4 border-0 border-t border-line" />\n'

markdown.renderer.rules.code_inline = (tokens, index) => {
  const escaped = markdown.utils.escapeHtml(tokens[index].content)
  return `<code class="rounded-small border border-line/70 bg-surface-sunken px-1.5 py-0.5 font-mono text-[12px] text-ink">${escaped}</code>`
}

markdown.renderer.rules.fence = (tokens, index) => {
  const token = tokens[index]
  return (
    '<pre class="my-2.5 overflow-auto rounded-control border border-line bg-surface-sunken p-3 font-mono text-[12px] leading-relaxed text-ink">' +
    `<code>${markdown.utils.escapeHtml(token.content)}</code></pre>\n`
  )
}

markdown.renderer.rules.link_open = (tokens, index, options, _env, self) => {
  const token = tokens[index]
  token.attrSet('target', '_blank')
  token.attrSet('rel', 'noopener noreferrer')
  token.attrSet('class', 'text-brand underline')
  return self.renderToken(tokens, index, options)
}

export function renderMarkdown(text: string | null | undefined): string {
  if (!text) return ''
  return markdown.render(text)
}
