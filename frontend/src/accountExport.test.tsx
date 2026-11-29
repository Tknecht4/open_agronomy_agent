import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import OpenAgronomyInfoPages from './OpenAgronomyInfoPages'

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

describe('workspace backup, restore, and JSON export', () => {
  it('downloads a verified zip backup from POST /api/workspace/backup', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ 'content-disposition': 'attachment; filename="open-agronomy-backup-20261129-120000.zip"' }),
      blob: async () => new Blob(['zip-bytes'], { type: 'application/zip' }),
    })
    vi.stubGlobal('fetch', fetchMock)
    const create = vi.fn().mockReturnValue('blob:backup-zip')
    const revoke = vi.fn()
    vi.stubGlobal('URL', class extends URL { static createObjectURL = create; static revokeObjectURL = revoke })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)

    render(<OpenAgronomyInfoPages page="privacy" />)
    fireEvent.click(screen.getByRole('button', { name: /Download backup \(\.zip\)/i }))

    expect(await screen.findByRole('status')).toHaveTextContent('open-agronomy-backup-20261129-120000.zip')
    expect(fetchMock).toHaveBeenCalledWith('/api/workspace/backup', expect.objectContaining({
      method: 'POST',
      cache: 'no-store',
    }))
    expect(click).toHaveBeenCalledOnce()
    expect((click.mock.instances[0] as HTMLAnchorElement).download).toBe('open-agronomy-backup-20261129-120000.zip')
    expect(revoke).toHaveBeenCalledWith('blob:backup-zip')
  })

  it('requires explicit confirmation before restoring a backup archive and shows restored counts', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        restored: true,
        backup_id: 'bkp-2026-11-29',
        counts: { farms: 2, fields: 5, records: 14, sessions: 3 },
      }),
    })
    vi.stubGlobal('fetch', fetchMock)

    render(<OpenAgronomyInfoPages page="privacy" />)
    const input = screen.getByLabelText('Restore from backup (.zip)') as HTMLInputElement
    const archive = new File(['PK-backup'], 'my-farm-backup.zip', { type: 'application/zip' })
    fireEvent.change(input, { target: { files: [archive] } })

    const dialog = await screen.findByRole('dialog', { name: 'Restore workspace from backup?' })
    expect(within(dialog).getByText(/my-farm-backup\.zip/)).toBeVisible()
    expect(within(dialog).getByText(/replace your current local farms, fields/i)).toBeVisible()
    expect(fetchMock).not.toHaveBeenCalled()

    fireEvent.click(within(dialog).getByRole('button', { name: 'Replace workspace & restore' }))

    expect(await screen.findByText(/Workspace restored · bkp-2026-11-29/)).toBeInTheDocument()
    expect(screen.getByText('Farms: 2')).toBeInTheDocument()
    expect(screen.getByText('Fields: 5')).toBeInTheDocument()
    expect(screen.getByText('Field records: 14')).toBeInTheDocument()
    expect(screen.getByText('Conversations: 3')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Reload workspace now/i })).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith('/api/workspace/restore', expect.objectContaining({
      method: 'POST',
      body: expect.any(FormData),
    }))
  })

  it('downloads a valid local workspace JSON export without navigating away', async () => {
    const payload = { schema_version: 'open_agronomy_agent.workspace_export.v1', user: { id: 'local' }, workspaces: [] }
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => payload }))
    const create = vi.fn().mockReturnValue('blob:synthetic')
    const revoke = vi.fn()
    vi.stubGlobal('URL', class extends URL { static createObjectURL = create; static revokeObjectURL = revoke })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
    render(<OpenAgronomyInfoPages page="privacy" />)
    fireEvent.click(screen.getByRole('button', { name: 'Export workspace JSON' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Workspace JSON downloaded')
    expect(fetch).toHaveBeenCalledWith('/api/workspace/export', { cache: 'no-store' })
    expect(create).toHaveBeenCalledWith(expect.any(Blob))
    expect(click).toHaveBeenCalledOnce()
    expect((click.mock.instances[0] as HTMLAnchorElement).download).toMatch(/^open-agronomy-workspace-.*\.json$/)
    expect(revoke).toHaveBeenCalledWith('blob:synthetic')
    expect(screen.getByRole('heading', { name: 'Local-first data boundary' })).toBeVisible()
  })

  it.each([
    { status: 401, ok: false, json: async () => ({}), message: 'requires an active local session' },
    { status: 503, ok: false, json: async () => ({}), message: 'could not be prepared' },
    { status: 200, ok: true, json: async () => ({ schema_version: 'phase6.account_data_export.v1' }), message: 'did not return a workspace export' },
    { status: 200, ok: true, json: async () => ({ schema_version: 'wrong' }), message: 'did not return a workspace export' },
  ])('reports JSON export failures in place without a bogus download', async response => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(response))
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
    render(<OpenAgronomyInfoPages page="privacy" />)
    fireEvent.click(screen.getByRole('button', { name: 'Export workspace JSON' }))
    expect(await screen.findByRole('status')).toHaveTextContent(response.message)
    expect(click).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Export workspace JSON' })).toBeEnabled()
  })
})
