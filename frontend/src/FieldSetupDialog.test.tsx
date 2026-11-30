import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { StrictMode, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FieldSetupDialog, importedFieldGeometry, type NewFieldDraft } from './FieldSetupDialog'
import { WorkspaceDialog } from './WorkspaceDialog'
import { ApiError, apiUpload } from './api'

vi.mock('./api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./api')>()
  return { ...actual, apiUpload: vi.fn() }
})
const samplePolygon = {
  kind: 'polygon' as const,
  points: [
    { lat: 53.3, lon: -113.6 },
    { lat: 53.3, lon: -113.59 },
    { lat: 53.31, lon: -113.59 },
  ],
  acres: 80,
}

vi.mock('./LeafletFieldMap', () => ({
  LeafletFieldMap: ({ geometry, mode, scrollWheelZoom, hideUndoRedoActions, onGeometryChange }: { geometry: { kind: string; point?: { lon: number }; points?: Array<{ lat: number; lon: number }> }; mode: string; scrollWheelZoom?: boolean; hideUndoRedoActions?: boolean; onGeometryChange: (value: unknown) => void }) =>
    <div data-testid="mock-map" data-mode={mode} data-kind={geometry.kind} data-scroll-wheel={String(scrollWheelZoom)} data-hide-undo={String(hideUndoRedoActions)} data-lon={geometry.kind === 'point' ? geometry.point?.lon : geometry.points?.[0]?.lon} data-points={geometry.kind === 'polygon' ? geometry.points?.length : 0}>
      <button type="button" disabled={mode === 'inspect'} onClick={() => onGeometryChange(samplePolygon)}>Draw map boundary</button>
      <button type="button" disabled={mode !== 'boundary'} onClick={() => {
        const nextPoints = [...(geometry.kind === 'polygon' && geometry.points ? geometry.points : []), { lat: 53.3 + ((geometry.points?.length || 0) * 0.01), lon: -113.6 }]
        onGeometryChange({ kind: 'polygon', points: nextPoints, acres: 0 })
      }}>Add draft corner</button>
    </div>,
}))

const uploadMock = vi.mocked(apiUpload)
const openWizard = (onSave: (draft: NewFieldDraft) => Promise<void> = vi.fn().mockResolvedValue(undefined), onClose = vi.fn()) => {
  render(<FieldSetupDialog onSave={onSave} onClose={onClose} allowNetwork={false} />)
  return { onSave, onClose }
}
const moveToLocation = () => {
  fireEvent.change(screen.getByLabelText('Field name'), { target: { value: 'North field' } })
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
}
const polygon = (west: number) => ({ type: 'Polygon', coordinates: [[[west, 53.3], [west + 0.01, 53.3], [west + 0.01, 53.31], [west, 53.3]]] })
const uploadPayload = (geometry: any) => ({
  schema_version: 'boundary-upload-v1', filename: 'fields.geojson', source_format: 'geojson', feature_count: 1,
  selected_feature_id: 'feature-a', geometry, geometry_type: geometry.type,
  feature_collection: { type: 'FeatureCollection', features: [{ type: 'Feature', id: 'feature-a', geometry, properties: {} }] },
  feature_summaries: [{ id: 'feature-a', label: 'North', geometry_type: geometry.type, acres: 10, selected: true, bbox: [], properties: {} }],
})

beforeEach(() => { uploadMock.mockReset() })
afterEach(() => { vi.clearAllMocks() })

describe('new field setup', () => {
  it('starts in boundary draw mode without pin or data-only options and requires a valid boundary', async () => {
    openWizard()
    moveToLocation()
    const map = await screen.findByTestId('mock-map')
    expect(map).toHaveAttribute('data-mode', 'boundary')
    expect(map).toHaveAttribute('data-scroll-wheel', 'false')
    expect(map).toHaveAttribute('data-hide-undo', 'true')
    expect(screen.queryByRole('button', { name: /Place a pin/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /No location yet/i })).not.toBeInTheDocument()
    // Single unified Undo/Redo in wizard Step 2 (no competing coordinate undo/redo buttons)
    fireEvent.click(screen.getByText('Edit coordinates with keyboard'))
    expect(screen.getByText(/Review it, then continue/)).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /undo/i })).toHaveLength(1)
    expect(screen.getAllByRole('button', { name: /redo/i })).toHaveLength(1)
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Draw map boundary' }))
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Redo' }))
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled()
  })

  it('keeps boundary draw mode and disables Edit boundary while undoing incomplete 1- and 2-point drafts', async () => {
    openWizard()
    moveToLocation()
    const map = await screen.findByTestId('mock-map')
    const editBoundary = screen.getByRole('button', { name: 'Edit boundary' })
    expect(map).toHaveAttribute('data-mode', 'boundary')
    expect(editBoundary).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: 'Add draft corner' }))
    expect(map).toHaveAttribute('data-points', '1')
    expect(editBoundary).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: 'Add draft corner' }))
    expect(map).toHaveAttribute('data-points', '2')
    expect(editBoundary).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
    expect(map).toHaveAttribute('data-points', '1')
    expect(map).toHaveAttribute('data-mode', 'boundary')
    expect(editBoundary).toBeDisabled()

    // Completing a polygon enables Edit boundary; undoing back to < 3 points returns to draw mode.
    fireEvent.click(screen.getByRole('button', { name: 'Draw map boundary' }))
    expect(editBoundary).toBeEnabled()
    fireEvent.click(editBoundary)
    expect(map).toHaveAttribute('data-mode', 'edit')
    fireEvent.click(screen.getByRole('button', { name: 'Undo' }))
    expect(map).toHaveAttribute('data-points', '1')
    expect(map).toHaveAttribute('data-mode', 'boundary')
  })

  it('rejects point-only boundary uploads with a clear error', async () => {
    uploadMock.mockResolvedValueOnce(uploadPayload({ type: 'Point', coordinates: [-113.6, 53.3] }) as never)
    openWizard()
    moveToLocation()
    fireEvent.change(screen.getByLabelText('Import field boundary'), { target: { files: [new File(['{}'], 'pin.geojson', { type: 'application/json' })] } })
    expect(await screen.findByRole('alert')).toHaveTextContent(/must be a polygon/i)
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
  })

  it('requires a name, retains free-form crop, and accepts zero coordinates for boundary vertices', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    openWizard(onSave)
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Field name'), { target: { value: 'Equator plot' } })
    fireEvent.change(screen.getByLabelText(/Crop/), { target: { value: 'Experimental crop' } })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByText('Edit coordinates with keyboard'))
    const addCorner = (lat: string, lon: string) => {
      fireEvent.change(screen.getByLabelText('Draft latitude'), { target: { value: lat } })
      fireEvent.change(screen.getByLabelText('Draft longitude'), { target: { value: lon } })
      fireEvent.click(screen.getByRole('button', { name: /Add vertex/ }))
    }
    addCorner('0', '0')
    addCorner('0', '0.01')
    addCorner('0.01', '0.01')
    expect(await screen.findByTestId('mock-map')).toHaveAttribute('data-kind', 'polygon')
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(screen.getByText('Experimental crop')).toBeInTheDocument()
    expect(screen.queryByLabelText('Province / jurisdiction')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(onSave).toHaveBeenCalledOnce())
    expect(onSave.mock.calls[0][0]).toMatchObject({
      name: 'Equator plot',
      crop: 'Experimental crop',
      jurisdiction: '',
      geometry: expect.objectContaining({ kind: 'polygon' }),
    })
  })

  it('rejects blank, ambiguous, and out-of-range coordinates without advancing', () => {
    openWizard()
    moveToLocation()
    fireEvent.click(screen.getByText('Edit coordinates with keyboard'))
    fireEvent.click(screen.getByRole('button', { name: 'Add vertex' }))
    expect(screen.getByRole('alert')).toHaveTextContent(/valid decimal latitude/i)
    expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('Draft latitude'), { target: { value: '0x10' } })
    fireEvent.change(screen.getByLabelText('Draft longitude'), { target: { value: '-113.6' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add vertex' }))
    expect(screen.getByRole('alert')).toHaveTextContent(/valid decimal latitude/i)
    fireEvent.change(screen.getByLabelText('Draft latitude'), { target: { value: '91' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add vertex' }))
    expect(screen.getByRole('alert')).toHaveTextContent(/valid decimal latitude/i)
    expect(screen.getByTestId('mock-map')).toHaveAttribute('data-kind', 'none')
  })

  it('confirms draft loss on cancel and never calls save', () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    const onClose = vi.fn()
    openWizard(onSave, onClose)
    fireEvent.change(screen.getByLabelText('Field name'), { target: { value: 'Draft name' } })
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByRole('alertdialog', { name: 'Discard field draft?' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }))
    expect(screen.getByLabelText('Field name')).toHaveValue('Draft name')
    fireEvent(screen.getByRole('dialog'), new Event('cancel', { bubbles: true, cancelable: true }))
    fireEvent.click(screen.getByRole('button', { name: 'Discard draft' }))
    expect(onClose).toHaveBeenCalledOnce()
    expect(onSave).not.toHaveBeenCalled()
  })

  it('retains the draft after a failed save and retries the same values', async () => {
    const onSave = vi.fn().mockRejectedValueOnce(new Error('Server unavailable')).mockResolvedValueOnce(undefined)
    openWizard(onSave)
    moveToLocation()
    fireEvent.click(await screen.findByRole('button', { name: 'Draw map boundary' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Server unavailable')
    expect(screen.getByText('North field')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2))
    expect(onSave.mock.calls[1][0]).toEqual(onSave.mock.calls[0][0])
  })

  it('selects uploaded features by stable ID, even if summaries are in another order', async () => {
    const a = polygon(-113.6)
    const b = polygon(-114.2)
    uploadMock.mockResolvedValueOnce({
      ...uploadPayload(b), feature_count: 2, selected_feature_id: 'feature-b',
      feature_collection: { type: 'FeatureCollection', features: [
        { type: 'Feature', id: 'feature-b', geometry: b, properties: {} },
        { type: 'Feature', id: 'feature-a', geometry: a, properties: {} },
      ] },
      feature_summaries: [
        { id: 'feature-a', label: 'East field', geometry_type: 'Polygon', acres: 10 },
        { id: 'feature-b', label: 'West field', geometry_type: 'Polygon', acres: 10 },
      ],
    } as never)
    openWizard()
    moveToLocation()
    fireEvent.change(screen.getByLabelText('Import field boundary'), { target: { files: [new File(['{}'], 'fields.geojson', { type: 'application/json' })] } })
    expect(await screen.findByTestId('mock-map')).toHaveAttribute('data-lon', '-114.2')
    fireEvent.change(screen.getByLabelText('Field in this file'), { target: { value: 'feature-a' } })
    expect(screen.getByTestId('mock-map')).toHaveAttribute('data-lon', '-113.6')
  })

  it('preserves holes and multipart geometry without flattening the saved boundary', async () => {
    const exterior = polygon(-113.6).coordinates[0]
    const interiorHole = [[-113.594, 53.301], [-113.591, 53.301], [-113.591, 53.304], [-113.594, 53.301]]
    const complete = { type: 'MultiPolygon', coordinates: [[exterior], [polygon(-114).coordinates[0]]] }
    const holes = { type: 'Polygon', coordinates: [exterior, interiorHole] }
    expect(importedFieldGeometry(holes)).toMatchObject({ kind: 'geojson', geojson: holes })
    expect(importedFieldGeometry(complete)).toMatchObject({ kind: 'geojson', geojson: complete })
    uploadMock.mockResolvedValueOnce(uploadPayload(complete) as never)
    const onSave = vi.fn().mockResolvedValue(undefined)
    openWizard(onSave)
    moveToLocation()
    fireEvent.change(screen.getByLabelText('Import field boundary'), { target: { files: [new File(['{}'], 'fields.geojson')] } })
    await waitFor(() => expect(screen.getByTestId('mock-map')).toHaveAttribute('data-kind', 'geojson'))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(onSave).toHaveBeenCalled())
    expect(onSave.mock.calls[0][0].geometry.geojson).toEqual(complete)
  })

  it('drops upload provenance when the user replaces its boundary with a manually drawn boundary', async () => {
    const onSave = vi.fn().mockResolvedValue(undefined)
    uploadMock.mockResolvedValueOnce(uploadPayload(polygon(-113.6)) as never)
    openWizard(onSave)
    moveToLocation()
    fireEvent.change(screen.getByLabelText('Import field boundary'), { target: { files: [new File(['{}'], 'fields.geojson')] } })
    expect(await screen.findByText(/Imported from fields.geojson/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Draw boundary' }))
    expect(screen.queryByText(/Imported from fields.geojson/)).not.toBeInTheDocument()
    fireEvent.click(await screen.findByRole('button', { name: 'Draw map boundary' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(onSave).toHaveBeenCalledOnce())
    expect(onSave.mock.calls[0][0]).toMatchObject({ geometry: { kind: 'polygon' }, notes: '' })
  })

  it('ignores an upload response after its dialog is removed during navigation', async () => {
    let resolveUpload!: (value: any) => void
    uploadMock.mockReturnValueOnce(new Promise(resolve => { resolveUpload = resolve }))
    function Host() {
      const [open, setOpen] = useState(true)
      return <><button type="button" onClick={() => setOpen(false)}>Leave page</button>{open ? <FieldSetupDialog onSave={vi.fn()} onClose={() => setOpen(false)} allowNetwork={false} /> : null}</>
    }
    render(<Host />)
    moveToLocation()
    fireEvent.change(screen.getByLabelText('Import field boundary'), { target: { files: [new File(['{}'], 'fields.geojson')] } })
    expect(await screen.findByRole('button', { name: 'Draw map boundary' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Leave page' }))
    resolveUpload(uploadPayload(polygon(-113.6)))
    await waitFor(() => expect(screen.queryByText(/Imported from fields.geojson/)).not.toBeInTheDocument())
  })

  it('completes an upload after StrictMode replays mount effects', async () => {
    uploadMock.mockResolvedValueOnce(uploadPayload(polygon(-113.6)) as never)
    render(<StrictMode><FieldSetupDialog onSave={vi.fn()} onClose={vi.fn()} allowNetwork={false} /></StrictMode>)
    moveToLocation()
    fireEvent.change(screen.getByLabelText('Import field boundary'), { target: { files: [new File(['{}'], 'fields.geojson')] } })
    expect(await screen.findByText(/Imported from fields.geojson/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Continue' })).toBeEnabled()
  })

  it('shows a failed save and unlocks retry after StrictMode replays mount effects', async () => {
    const onSave = vi.fn().mockRejectedValueOnce(new Error('Temporary save failure')).mockResolvedValueOnce(undefined)
    render(<StrictMode><FieldSetupDialog onSave={onSave} onClose={vi.fn()} allowNetwork={false} /></StrictMode>)
    moveToLocation()
    fireEvent.click(await screen.findByRole('button', { name: 'Draw map boundary' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Temporary save failure')
    expect(screen.getByRole('button', { name: 'Save field' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2))
  })

  it('lets the grower pick a farm and rotates operationId when editing after a 4xx rejection', async () => {
    const onSave = vi.fn()
      .mockRejectedValueOnce(new ApiError(422, 'Name rejected'))
      .mockResolvedValueOnce(undefined)
    render(
      <FieldSetupDialog
        onSave={onSave}
        onClose={vi.fn()}
        allowNetwork={false}
        initialFarmId="farm-a"
        farms={[
          { id: 'farm-a', workspace_id: 'ws', name: 'Home farm', revision: 1, archived: 0 },
          { id: 'farm-b', workspace_id: 'ws', name: 'North farm', revision: 1, archived: 0 },
        ]}
      />,
    )
    const farmSelect = screen.getByLabelText('Assign to farm')
    expect(farmSelect).toHaveValue('farm-a')
    fireEvent.change(farmSelect, { target: { value: 'farm-b' } })
    moveToLocation()
    fireEvent.click(await screen.findByRole('button', { name: 'Draw map boundary' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Name rejected')
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.change(screen.getByLabelText('Field name'), { target: { value: 'North field revised' } })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2))
    expect(onSave.mock.calls[1][0]).toMatchObject({ name: 'North field revised', farmId: 'farm-b' })
    expect(onSave.mock.calls[1][0].operationId).not.toBe(onSave.mock.calls[0][0].operationId)
  })

  it('does not rotate operationId on 409 conflicts and ignores archived initialFarmId', async () => {
    const onSave = vi.fn()
      .mockRejectedValueOnce(new ApiError(409, 'Conflict'))
      .mockResolvedValueOnce(undefined)
    render(
      <FieldSetupDialog
        onSave={onSave}
        onClose={vi.fn()}
        allowNetwork={false}
        initialFarmId="farm-archived"
        farms={[
          { id: 'farm-archived', workspace_id: 'ws', name: 'Old farm', revision: 1, archived: 1 },
          { id: 'farm-a', workspace_id: 'ws', name: 'Home farm', revision: 1, archived: 0 },
        ]}
      />,
    )
    expect(screen.getByLabelText('Assign to farm')).toHaveValue('')
    moveToLocation()
    fireEvent.click(await screen.findByRole('button', { name: 'Draw map boundary' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Conflict')
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.click(screen.getByRole('button', { name: 'Back' }))
    fireEvent.change(screen.getByLabelText('Field name'), { target: { value: 'North field retry' } })
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save field' }))
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2))
    expect(onSave.mock.calls[1][0].operationId).toBe(onSave.mock.calls[0][0].operationId)
    expect(onSave.mock.calls[1][0].farmId).toBeNull()
  })
})

it('restores focus to the opener and routes Escape through the dialog close handler', () => {
  function Host() {
    const [open, setOpen] = useState(false)
    return <><button type="button" onClick={() => setOpen(true)}>Open panel</button>{open ? <WorkspaceDialog title="Test panel" onClose={() => setOpen(false)}><p>Panel body</p></WorkspaceDialog> : null}</>
  }
  render(<Host />)
  const opener = screen.getByRole('button', { name: 'Open panel' })
  opener.focus()
  fireEvent.click(opener)
  expect(screen.getByRole('button', { name: 'Close Test panel' })).toHaveFocus()
  fireEvent(screen.getByRole('dialog'), new Event('cancel', { bubbles: true, cancelable: true }))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(opener).toHaveFocus()
})
