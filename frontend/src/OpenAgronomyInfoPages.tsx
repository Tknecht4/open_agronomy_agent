import { useState } from 'react'
import './InfoPages.css'

const dataBoundaries = [
  {
    title: 'Local-first field data',
    body:
      'Drawn and uploaded fields, field records, conversations, answers, and traces stay on your machine in the local SQLite workspace. Exact geometry stays in the field record and is omitted from operational answer traces and ordinary exports.',
  },
  {
    title: 'Review exports',
    body:
      'Review exports are created only when you request them. They include the visible answer, field context, retrieved evidence names, map evidence, and public source checks, while excluding raw internal prompt messages.',
  },
  {
    title: 'Training boundary',
    body:
      'Your local workspace data is never sent for training. Evaluation cases and answers are kept separate from runtime retrieval, knowledge graphs, and workspace storage.',
  },
  {
    title: 'Public sources',
    body:
      'Public soil, weather, crop-cover, pesticide-label, irrigation, and regional source cards provide context for decision support. They are not field truth, legal label interpretation, or an agronomist replacement.',
  },
  {
    title: 'Storage & security',
    body:
      'No usage telemetry is sent. Local SQLite is not application-encrypted: protect this machine with disk encryption (such as FileVault) and private file permissions.',
  },
]

const VALID_EXPORT_SCHEMAS = new Set([
  'open_agronomy_agent.workspace_export.v1',
  'phase6.account_data_export.v1',
])

function PrivacyPage() {
  const [exporting, setExporting] = useState(false)
  const [exportStatus, setExportStatus] = useState('')
  const exportWorkspace = async () => {
    setExporting(true)
    setExportStatus('')
    try {
      const response = await fetch('/api/workspace/export', { cache: 'no-store' })
      if (response.status === 401) throw new Error('Workspace export requires an active local session. Your local field records have not changed.')
      if (!response.ok) throw new Error('Workspace export could not be prepared. Try again when the local server is available.')
      const payload = await response.json()
      if (!VALID_EXPORT_SCHEMAS.has(payload?.schema_version)) {
        throw new Error('The server did not return a workspace export. Check the server connection and try again.')
      }
      const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' }))
      const link = document.createElement('a')
      link.href = url
      link.download = `open-agronomy-workspace-${new Date().toISOString().slice(0, 10)}.json`
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
      setExportStatus('Workspace data downloaded. Keep this file private.')
    } catch (error) {
      setExportStatus(error instanceof Error ? error.message : 'Workspace export is unavailable. Try again when the local server is available.')
    } finally {
      setExporting(false)
    }
  }
  return (
    <div className="privacy-page">
      <section className="privacy-hero">
        <h2>Local-first data boundary</h2>
        <p>
          Open Agronomy Agent runs locally on your machine. Your farms, fields, records, and conversations stay in your
          local workspace, exports are user-initiated, and external public API calls occur only in online mode when you
          request them.
        </p>
      </section>
      <section className="privacy-grid">
        {dataBoundaries.map((item) => (
          <article key={item.title}>
            <strong>{item.title}</strong>
            <p>{item.body}</p>
          </article>
        ))}
      </section>
      <section className="privacy-flow">
        <h2>What leaves this machine</h2>
        <div>
          <article>
            <span>Offline mode</span>
            <strong>No public API calls</strong>
            <p>Weather, map, label, and other public adapters are blocked before a request is made. Local packs and cached evidence remain available.</p>
          </article>
          <article>
            <span>Online mode</span>
            <strong>Minimum query, traced</strong>
            <p>Online source checks may send coordinates, map bounds, or a field boundary when an adapter needs them. Answer-time checks retain source and status receipts; map browsing also requests imagery and regional layers.</p>
          </article>
          <article>
            <span>Export and backup</span>
            <strong>User initiated</strong>
            <p>Exports contain private workspace data. They are written only when you download them and should be stored privately.</p>
          </article>
        </div>
      </section>
      <section className="privacy-boundary">
        <h2>Local workspace export</h2>
        <p>
          Download a JSON copy of your local workspace records for inspection or backup. Keep the downloaded file private.
        </p>
        <button type="button" className="manifest-link" disabled={exporting} onClick={() => void exportWorkspace()}>
          {exporting ? 'Preparing workspace export…' : 'Export workspace data'}
        </button>
        {exportStatus ? <p role="status">{exportStatus}</p> : null}
      </section>
    </div>
  )
}

function AboutPage() {
  return (
    <div className="about-page">
      <section>
        <h2>An evidence-grounded local field workspace</h2>
        <p>
          Open Agronomy Agent helps organize farms, fields, records, and agronomy questions locally — retrieving
          governed evidence, surfacing uncertainty, and keeping missing measurements explicit.
        </p>
      </section>
      <section>
        <h2>Safety boundary</h2>
        <p>
          This is decision support. It does not replace a local agronomist, current product labels, legal
          authority, crop insurance requirements, or region-specific recommendation systems.
        </p>
      </section>
    </div>
  )
}

export default function OpenAgronomyInfoPages({ page }: { page: 'privacy' | 'about' }) {
  return page === 'privacy' ? <PrivacyPage /> : <AboutPage />
}
