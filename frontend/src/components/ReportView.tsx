import { useState } from 'react'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import type { Report } from '../lib/types'

export default function ReportView({ reports, active }: { reports: Report[]; active: boolean }) {
  const [picked, setPicked] = useState<number | null>(null) // null follows the newest
  const [copied, setCopied] = useState('')
  const report = reports.find((r) => r.version === picked) ?? reports.at(-1)

  if (!report) {
    return <p className="empty">{active
      ? 'The first draft appears here once research is done.'
      : 'This run stopped before a draft was written. Any findings are in the Tasks tab.'}</p>
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(report!.content_md)
      setCopied('Copied')
    } catch {
      setCopied("Couldn't copy. Download the file instead.")
    }
    setTimeout(() => setCopied(''), 2500)
  }

  function download() {
    const url = URL.createObjectURL(new Blob([report!.content_md], { type: 'text/markdown' }))
    const link = Object.assign(document.createElement('a'), { href: url, download: `report-v${report!.version}.md` })
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  return (
    <div className="report-layout">
      <article className="report">
        <Markdown
          remarkPlugins={[remarkGfm]}
          // Report text is built from web content. Raw HTML is ignored by default, and
          // images are removed so that opening a report cannot call a tracking URL.
          disallowedElements={['img']}
          components={{
            // Unsafe link targets are blanked by react-markdown; show those as plain text.
            a: ({ href, children }) => href
              ? <a href={href} target="_blank" rel="noopener noreferrer">{children}</a>
              : <span>{children}</span>,
          }}>
          {report.content_md}
        </Markdown>
      </article>
      <aside className="review" aria-label="Versions and review">
        <div className="versions" role="group" aria-label="Report version">
          {reports.map((r) => (
            <button key={r.version} aria-pressed={r.version === report.version}
              onClick={() => setPicked(r.version === reports.at(-1)!.version ? null : r.version)}>
              <span>Version {r.version}</span>
              <span>{r.critic_score === null ? 'Not reviewed' : `${r.critic_score} / 10`}</span>
            </button>
          ))}
        </div>
        {report.critic_feedback && <div className="feedback"><h3>Critic's feedback</h3><p>{report.critic_feedback}</p></div>}
        <div className="export">
          <button className="button" onClick={() => void copy()}>Copy Markdown</button>
          <button className="button" onClick={download}>Download .md</button>
          <p className="note" role="status">{copied || 'You can paste the copied Markdown into a Notion page.'}</p>
        </div>
      </aside>
    </div>
  )
}
