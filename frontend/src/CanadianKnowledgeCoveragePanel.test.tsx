import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import CanadianKnowledgeCoveragePanel from './CanadianKnowledgeCoveragePanel'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('Installed public knowledge panel', () => {
  it('renders installed offline reference corpora and knowledge graphs from the slimmed API', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true,
      json: async () => ({
        status: 'ready',
        store_id: 'open-agronomy-local-v1',
        total_documents: 1280,
        corpora: [
          {
            id: 'ca_prairie_soil',
            label: 'Prairie Soil & Fertility Reference',
            jurisdiction: 'Alberta, Saskatchewan, Manitoba',
            row_count: 840,
            status: 'ready',
          },
          {
            id: 'ca_crop_protection',
            label: 'Canadian Crop Management Guide',
            jurisdiction: 'Canada',
            document_count: 440,
            status: 'installed',
          },
        ],
        knowledge_graphs: [
          {
            id: 'agronomy_kg_v1',
            label: 'Agronomy Diagnostic Graph',
            node_count: 312,
            edge_count: 845,
            status: 'ready',
          },
        ],
      }),
    })))

    render(<CanadianKnowledgeCoveragePanel />)

    expect(await screen.findByText('Installed public knowledge')).toBeInTheDocument()
    expect(screen.getByText('Ready locally')).toBeInTheDocument()
    expect(screen.getByText('1,280')).toBeInTheDocument()
    expect(screen.getByText('Prairie Soil & Fertility Reference')).toBeInTheDocument()
    expect(screen.getByText('Alberta, Saskatchewan, Manitoba')).toBeInTheDocument()
    expect(screen.getByText('840 documents')).toBeInTheDocument()
    expect(screen.getByText('Agronomy Diagnostic Graph')).toBeInTheDocument()
    expect(screen.getByText('312 nodes · 845 edges')).toBeInTheDocument()
    expect(screen.queryByText(/Advisory blocked/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/open gates/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Independent review packets/i)).not.toBeInTheDocument()
  })

  it('gracefully renders fallback coverage fields without maintainer pipeline jargon', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true,
      json: async () => ({
        available: true,
        summary: {
          governed_local_rows: 1046,
          governed_local_sources: 29,
        },
        provinces: [
          { province: 'Alberta', coverage_label: 'Bounded context' },
        ],
      }),
    })))

    render(<CanadianKnowledgeCoveragePanel />)

    expect(await screen.findByText('Ready locally')).toBeInTheDocument()
    expect(screen.getByText('1,046')).toBeInTheDocument()
    expect(screen.getByText('29')).toBeInTheDocument()
    expect(screen.getByText('Alberta')).toBeInTheDocument()
    expect(screen.queryByText(/Advisory blocked/i)).not.toBeInTheDocument()
  })

  it('fails closed when coverage cannot load and never exposes internal paths', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true,
      json: async () => ({
        available: false,
        status: 'unavailable',
        message: 'Missing artifact /private/example/runtime/report.json',
      }),
    })))

    render(<CanadianKnowledgeCoveragePanel />)

    expect(await screen.findByText('Unavailable')).toBeInTheDocument()
    expect(screen.getByText(/could not be loaded from the local server/i)).toBeInTheDocument()
    expect(screen.queryByText(/private\/example/)).not.toBeInTheDocument()
  })
})
