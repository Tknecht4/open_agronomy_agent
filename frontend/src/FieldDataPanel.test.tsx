import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { FieldDataPanel } from './FieldDataPanel'

const apiGet = vi.hoisted(() => vi.fn())
const apiPost = vi.hoisted(() => vi.fn())
vi.mock('./api', () => ({ apiGet, apiPost }))

const fieldId = 'saved-field-1'
const preview = {
  import_id: 'preview-1',
  status: 'preview',
  profile: {
    filename: 'samples.csv',
    content_sha256: 'a'.repeat(64),
    columns: ['field', 'year', 'nitrate'],
    row_count: 2,
    preview_rows: [
      { locator: { record: 2 }, values: { field: 'North', year: '2025', nitrate: '12' } },
      { locator: { record: 3 }, values: { field: 'South', year: '2025', nitrate: '14' } },
    ],
    warnings: ['Review field identifiers before committing.'],
  },
  mapping_suggestion: {},
}

function file() {
  const result = new File(['field,year,nitrate\nNorth,2025,12\n'], 'samples.csv', { type: 'text/csv' })
  Object.defineProperty(result, 'arrayBuffer', { value: async () => new TextEncoder().encode('field,year,nitrate\nNorth,2025,12\n').buffer })
  return result
}

describe('FieldDataPanel', () => {
  beforeEach(() => {
    apiGet.mockReset()
    apiPost.mockReset()
    apiGet.mockResolvedValue({ imports: [] })
  })

  it('renders unwrapped without fetching imagery providers and commits once source title is entered', async () => {
    const manifest = {
      import_id: 'preview-1',
      source: { title: 'Field lab export' },
      columns: [{ column: 'nitrate' }],
      row_count: 1,
    }
    apiPost.mockResolvedValueOnce(preview).mockResolvedValueOnce({ import: manifest })
    apiGet.mockImplementation(async () => ({ imports: apiPost.mock.calls.length > 1 ? [manifest] : [] }))
    render(<FieldDataPanel fieldContextId={fieldId} />)

    expect(await screen.findByText('No saved tables for this field.')).toBeInTheDocument()
    expect(apiGet).toHaveBeenCalledWith(`/api/fields/${fieldId}/data`)
    expect(apiGet).not.toHaveBeenCalledWith('/api/imagery/providers')
    expect(screen.queryByRole('region', { name: 'Field imagery scenes' })).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/CSV, TSV, or XLSX file/), { target: { files: [file()] } })

    expect(await screen.findByText('Review samples.csv')).toBeInTheDocument()
    expect(screen.getByText('2 rows · 3 columns')).toBeInTheDocument()
    expect(screen.getByText('Review field identifiers before committing.')).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: 'North' })).toBeInTheDocument()
    expect(apiPost).toHaveBeenCalledTimes(1)
    expect(apiPost).toHaveBeenCalledWith(`/api/fields/${fieldId}/data/preview`, expect.objectContaining({ filename: 'samples.csv' }))
    expect(screen.getByLabelText('nitrate aggregation')).toHaveValue('none')
    expect(screen.getByLabelText('nitrate value scope')).toHaveValue('unknown')
    expect(screen.getByRole('button', { name: 'Commit reviewed table' })).toBeDisabled()
    expect(screen.queryByLabelText(/I reviewed the field filters/)).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Add exact-value filter' }))
    fireEvent.change(screen.getByLabelText('Filter column'), { target: { value: 'field' } })
    fireEvent.change(screen.getByLabelText('Exact value'), { target: { value: 'North' } })
    fireEvent.change(screen.getByLabelText('nitrate role'), { target: { value: 'measurement' } })
    fireEvent.change(screen.getByLabelText('nitrate value scope'), { target: { value: 'record' } })
    fireEvent.change(screen.getByLabelText('nitrate unit'), { target: { value: 'mg/kg' } })
    fireEvent.change(screen.getByLabelText('Source title'), { target: { value: 'Field lab export' } })
    expect(screen.getByRole('button', { name: 'Commit reviewed table' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Commit reviewed table' }))

    await waitFor(() => expect(apiPost).toHaveBeenCalledTimes(2))
    expect(apiPost).toHaveBeenLastCalledWith(`/api/fields/${fieldId}/data/preview-1/commit`, {
      mapping: {
        filters: { field: 'North' },
        record_key: [],
        columns: [
          expect.objectContaining({ column: 'field', aggregation: 'none', value_scope: 'unknown' }),
          expect.objectContaining({ column: 'year', aggregation: 'none', value_scope: 'unknown' }),
          expect.objectContaining({ column: 'nitrate', role: 'measurement', unit: 'mg/kg', aggregation: 'none', value_scope: 'record' }),
        ],
        source: { title: 'Field lab export' },
      },
    })
    expect(await screen.findByText('Table committed to this field.')).toBeInTheDocument()
    expect(screen.queryByText('Review samples.csv')).not.toBeInTheDocument()
  })

  it('rejects oversized files locally and preserves a preview on permission failure', async () => {
    apiPost.mockResolvedValueOnce(preview).mockRejectedValueOnce(new Error('403: {"detail":"Field access denied"}'))
    render(<FieldDataPanel fieldContextId={fieldId} />)
    const oversized = file()
    Object.defineProperty(oversized, 'size', { value: 8 * 1024 * 1024 + 1 })
    fireEvent.change(screen.getByLabelText(/CSV, TSV, or XLSX file/), { target: { files: [oversized] } })
    expect(screen.getByRole('alert')).toHaveTextContent('8 MiB preview limit')
    expect(apiPost).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText(/CSV, TSV, or XLSX file/), { target: { files: [file()] } })
    expect(await screen.findByText('Review samples.csv')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Source title'), { target: { value: 'Source' } })
    fireEvent.click(screen.getByRole('button', { name: 'Commit reviewed table' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Field access denied')
    expect(screen.getByText('Review samples.csv')).toBeInTheDocument()
    expect(apiPost).toHaveBeenCalledTimes(2)
  })

  it('queries a committed import and presents readable source rows without raw JSON', async () => {
    const onAskQuestion = vi.fn()
    apiGet.mockResolvedValue({
      imports: [{
        import_id: 'committed-1', filename: 'samples.csv', row_count: 1,
        source_sha256: 'b'.repeat(64), source: { title: 'Lab export' },
        columns: [{ column: 'nitrate', aggregation: 'mean' }, { column: 'other_metric', aggregation: 'mean' }],
      }],
    })
    apiPost.mockResolvedValueOnce({
      operation: 'mean', column: 'nitrate', import_id: 'committed-1', value: 12, selected_row_count: 1, unit: 'mg/kg',
      source: { title: 'Lab export' }, locators: [{ record: 2 }], missing_count: 0,
      invalid_count: 1,
    })
    render(<FieldDataPanel fieldContextId={fieldId} onAskQuestion={onAskQuestion} />)
    expect(await screen.findByRole('option', { name: 'Lab export' })).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Query'), { target: { value: 'mean' } })
    fireEvent.change(screen.getByLabelText(/^Column/), { target: { value: 'nitrate' } })
    fireEvent.click(screen.getByRole('button', { name: 'Run table query' }))
    expect(await screen.findByText('Result:')).toHaveProperty('parentElement.textContent', 'Result: 12')
    expect(screen.getByText('Row 2')).toBeInTheDocument()
    expect(screen.queryByText(/"record":2/)).not.toBeInTheDocument()
    expect(screen.getByText(/Missing: 0 · Nonnumeric: 1/)).toBeInTheDocument()
    expect(apiPost).toHaveBeenCalledWith(`/api/fields/${fieldId}/data/committed-1/query`, {
      operation: 'mean', column: 'nitrate', limit: 25,
    })
    fireEvent.change(screen.getByLabelText(/^Column/), { target: { value: 'other_metric' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ask about this result' }))
    expect(onAskQuestion).toHaveBeenCalledWith('What is the mean nitrate in committed-1?')
  })
})
