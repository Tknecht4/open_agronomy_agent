import { useEffect, useState, type ChangeEvent, type FormEvent } from 'react'
import { apiGet, apiPost } from './api'
import './FieldDataPanel.css'

type DataRole = 'measurement' | 'context' | 'identifier'
type Aggregation = 'none' | 'mean' | 'sum' | 'unique'
type EvidenceRole = 'observation' | 'model_output' | 'interpretation' | 'regional_prior'
type ValueScope = 'unknown' | 'record' | 'field_season'
type ColumnMapping = {
  column: string
  label: string
  unit: string | null
  role: DataRole
  aggregation: Aggregation
  evidence_role: EvidenceRole
  value_scope: ValueScope
}
type Mapping = {
  filters: Record<string, string>
  record_key: string[]
  columns: ColumnMapping[]
  source: { title: string; url?: string; license?: string; citation?: string }
}
type Preview = {
  import_id: string
  status: 'preview'
  profile: {
    filename: string
    content_sha256: string
    columns: string[]
    row_count: number
    preview_rows: Array<{ locator?: Record<string, unknown>; values?: Record<string, unknown> } | Record<string, unknown>>
    encoding?: string
    delimiter?: string
    warnings?: string[]
  }
  mapping_suggestion?: Partial<Mapping>
}
type ImportManifest = Record<string, unknown> & { import_id?: string; id?: string }
type QueryOperation = 'rows' | 'count' | 'mean' | 'sum' | 'unique'

const MAX_FILE_BYTES = 8 * 1024 * 1024
const PREVIEW_ROWS = 5

function asObject(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {}
}

function asText(value: unknown): string {
  return value === null || value === undefined ? '' : String(value)
}

function readableError(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error)
  const match = message.match(/^\d+:\s*(.*)$/s)
  if (!match) return message
  try {
    const payload = JSON.parse(match[1]) as Record<string, unknown>
    const detail = payload.detail
    if (typeof detail === 'string') return detail
    if (detail && typeof detail === 'object') return asText(asObject(detail).message || asObject(detail).code) || message
  } catch {
    // The API can also return a plain-text error.
  }
  return message
}

async function base64File(file: File): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer())
  let binary = ''
  for (let offset = 0; offset < bytes.length; offset += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000))
  }
  return btoa(binary)
}

function manifestId(manifest: ImportManifest): string {
  return asText(manifest.import_id || manifest.id)
}

function sourceSummary(value: unknown): string {
  const source = asObject(value)
  return asText(source.title || source.name || source.url || value)
}

function readableRowLocators(locators: unknown): string[] {
  if (!Array.isArray(locators)) return []
  return locators
    .map((entry) => {
      const item = asObject(entry)
      const rowNum = item.record ?? item.row ?? item.row_number ?? item.line
      const sheet = asText(item.sheet)
      if (rowNum !== undefined && rowNum !== null && rowNum !== '') {
        return sheet ? `${sheet}, row ${asText(rowNum)}` : `Row ${asText(rowNum)}`
      }
      const pairs = Object.entries(item).filter(([, v]) => v !== null && v !== undefined && v !== '')
      return pairs.map(([k, v]) => `${k.replace(/_/g, ' ')} ${asText(v)}`).join(', ')
    })
    .filter(Boolean)
}

function TablePreview({ columns, rows, limit = PREVIEW_ROWS }: { columns: string[]; rows: Record<string, unknown>[]; limit?: number }) {
  return <div className="field-data-table-scroll"><table>
    <thead><tr>{columns.map((column) => <th key={column} scope="col">{column}</th>)}</tr></thead>
    <tbody>{rows.slice(0, limit).map((row, index) => <tr key={index}>
      {columns.map((column) => <td key={column}>{asText(row[column]) || '—'}</td>)}
    </tr>)}</tbody>
  </table></div>
}

export function FieldDataPanel({
  fieldContextId,
  onAskQuestion,
}: {
  fieldContextId: string
  onAskQuestion?: (question: string) => void
}) {
  const [preview, setPreview] = useState<Preview | null>(null)
  const [columns, setColumns] = useState<ColumnMapping[]>([])
  const [filters, setFilters] = useState<Array<{ column: string; value: string }>>([])
  const [recordKey, setRecordKey] = useState<string[]>([])
  const [source, setSource] = useState({ title: '', url: '', license: '', citation: '' })
  const [encoding, setEncoding] = useState('utf-8-sig')
  const [imports, setImports] = useState<ImportManifest[]>([])
  const [importsState, setImportsState] = useState('Loading saved tables…')
  const [selectedImport, setSelectedImport] = useState('')
  const [operation, setOperation] = useState<QueryOperation>('rows')
  const [queryColumn, setQueryColumn] = useState('')
  const [queryFilterColumn, setQueryFilterColumn] = useState('')
  const [queryFilterValue, setQueryFilterValue] = useState('')
  const [queryResult, setQueryResult] = useState<Record<string, unknown> | null>(null)
  const [queryState, setQueryState] = useState('')
  const [busy, setBusy] = useState<'preview' | 'commit' | 'query' | ''>('')
  const [dataError, setDataError] = useState('')

  useEffect(() => {
    let active = true
    setPreview(null)
    setColumns([])
    setFilters([])
    setImports([])
    setSelectedImport('')
    setQueryResult(null)
    setDataError('')
    setImportsState('Loading saved tables…')
    void apiGet<{ imports: ImportManifest[] }>(`/api/fields/${encodeURIComponent(fieldContextId)}/data`)
      .then((result) => {
        if (!active) return
        const next = Array.isArray(result.imports) ? result.imports : []
        setImports(next)
        setSelectedImport(manifestId(next[0] || {}))
        setImportsState(next.length ? `${next.length} saved table${next.length === 1 ? '' : 's'}.` : 'No saved tables for this field.')
      })
      .catch((error) => { if (active) setImportsState(`Could not load tables: ${readableError(error)}`) })
    return () => { active = false }
  }, [fieldContextId])

  const previewFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    setPreview(null)
    setDataError('')
    if (file.size > MAX_FILE_BYTES) {
      setDataError('This file exceeds the 8 MiB preview limit. Choose a smaller export.')
      return
    }
    if (!/\.(csv|tsv|xlsx)$/i.test(file.name)) {
      setDataError('Choose a CSV, TSV, or XLSX file.')
      return
    }
    setBusy('preview')
    try {
      const result = await apiPost<Preview>(`/api/fields/${encodeURIComponent(fieldContextId)}/data/preview`, {
        filename: file.name,
        base64_content: await base64File(file),
        ...(/\.xlsx$/i.test(file.name) ? {} : { encoding }),
      })
      const names = result.profile?.columns || []
      setColumns(names.map((name) => {
        const suggested = result.mapping_suggestion?.columns?.find((item) => item.column === name)
        return {
          column: name,
          label: suggested?.label || name,
          unit: suggested?.unit || null,
          role: suggested?.role || 'context',
          aggregation: 'none',
          evidence_role: suggested?.evidence_role || 'observation',
          value_scope: suggested?.value_scope || 'unknown',
        }
      }))
      setFilters([])
      setRecordKey([])
      setSource({ title: '', url: '', license: '', citation: '' })
      setPreview(result)
    } catch (error) {
      setDataError(`Preview failed: ${readableError(error)}`)
    } finally {
      setBusy('')
    }
  }

  const updateColumn = (name: string, patch: Partial<ColumnMapping>) => {
    setColumns((current) => current.map((column) => {
      if (column.column !== name) return column
      const updated = { ...column, ...patch }
      if (updated.value_scope === 'field_season' && (updated.aggregation === 'mean' || updated.aggregation === 'sum')) {
        updated.aggregation = 'none'
      }
      if (updated.value_scope !== 'record' && updated.aggregation === 'sum') updated.aggregation = 'none'
      return updated
    }))
  }

  const commit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!preview) return
    setDataError('')
    if (!source.title.trim()) {
      setDataError('Enter a source title before saving this table.')
      return
    }
    const selectedFilters = filters.filter((filter) => filter.column && filter.value !== '')
    if (selectedFilters.length !== filters.length || new Set(selectedFilters.map((filter) => filter.column)).size !== filters.length) {
      setDataError('Each exact-value filter needs a distinct column and a value.')
      return
    }
    if (columns.some((column) => column.aggregation === 'sum' && (column.value_scope !== 'record' || !recordKey.length))) {
      setDataError('Sum needs record-level values and a row identity column.')
      return
    }
    const mapping: Mapping = {
      filters: Object.fromEntries(selectedFilters.map(({ column, value }) => [column, value])),
      record_key: recordKey,
      columns,
      source: {
        title: source.title.trim(),
        ...(source.url.trim() ? { url: source.url.trim() } : {}),
        ...(source.license.trim() ? { license: source.license.trim() } : {}),
        ...(source.citation.trim() ? { citation: source.citation.trim() } : {}),
      },
    }
    setBusy('commit')
    try {
      const result = await apiPost<{ import: ImportManifest }>(
        `/api/fields/${encodeURIComponent(fieldContextId)}/data/${encodeURIComponent(preview.import_id)}/commit`,
        { mapping },
      )
      const next = await apiGet<{ imports: ImportManifest[] }>(`/api/fields/${encodeURIComponent(fieldContextId)}/data`)
      setImports(next.imports || [])
      setSelectedImport(manifestId(result.import || {}))
      setImportsState('Table committed to this field.')
      setPreview(null)
    } catch (error) {
      setDataError(`Commit failed; the preview remains available: ${readableError(error)}`)
    } finally {
      setBusy('')
    }
  }

  const runQuery = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (!selectedImport) return
    setQueryResult(null)
    setQueryState('Running table query…')
    setBusy('query')
    try {
      const result = await apiPost<Record<string, unknown>>(
        `/api/fields/${encodeURIComponent(fieldContextId)}/data/${encodeURIComponent(selectedImport)}/query`,
        {
          operation,
          ...(queryColumn ? { column: queryColumn } : {}),
          ...(queryFilterColumn && queryFilterValue ? { filters: { [queryFilterColumn]: queryFilterValue } } : {}),
          limit: 25,
        },
      )
      setQueryResult(result)
      setQueryState('Query complete.')
    } catch (error) {
      setQueryState(`Query failed: ${readableError(error)}`)
    } finally {
      setBusy('')
    }
  }

  const selectedManifest = imports.find((item) => manifestId(item) === selectedImport)
  const selectedColumnSpecs = Array.isArray(selectedManifest?.columns) ? selectedManifest.columns.map(asObject) : []
  const mappedColumns = Array.isArray(selectedManifest?.columns)
    ? selectedManifest.columns.map((item) => asText(asObject(item).column)).filter(Boolean)
    : []
  const queryRows = queryResult && Array.isArray(queryResult.rows) ? queryResult.rows as Record<string, unknown>[] : []
  const queryTableRows = queryRows.map((row) => asObject(row.values || row))
  const previewTableRows = (preview?.profile.preview_rows || []).map((row) => asObject(row.values || row))
  const queryRecord = queryResult ? asObject(queryResult) : {}
  const queryValue = queryRecord.value ?? queryRecord.result ?? queryRecord.count
  const displayedValue = typeof queryValue === 'number'
    ? queryValue.toLocaleString(undefined, { maximumSignificantDigits: 10 })
    : Array.isArray(queryValue) ? queryValue.map(asText).join(', ') : asText(queryValue)
  const querySource = queryRecord.source || selectedManifest?.source
  const locatorLabels = readableRowLocators(queryRecord.rowlocators || queryRecord.locators || queryRecord.row_locators || queryRecord.source_locators)
  const questionFromReceipt = () => {
    const receiptOperation = asText(queryRecord.operation)
    const receiptImport = asText(queryRecord.import_id)
    const receiptColumn = asText(queryRecord.column)
    if (!receiptImport) return null
    if (receiptOperation === 'count') return `How many records in ${receiptImport}?`
    if (receiptOperation === 'rows') return `Show rows from ${receiptImport}`
    if (!receiptColumn) return null
    if (receiptOperation === 'unique') return `List unique ${receiptColumn} in ${receiptImport}`
    if (receiptOperation === 'mean' || receiptOperation === 'sum') return `What is the ${receiptOperation} ${receiptColumn} in ${receiptImport}?`
    return null
  }
  const receiptQuestion = questionFromReceipt()

  return <div className="field-data-panel">
    <section aria-label="Field table import">
      <h3>Import a table</h3>
      <label>Text encoding
        <select value={encoding} onChange={(event) => setEncoding(event.target.value)} disabled={Boolean(busy)}>
          <option value="utf-8-sig">UTF-8</option><option value="latin-1">Latin-1</option>
        </select>
      </label>
      <label>CSV, TSV, or XLSX file (8 MiB maximum)
        <input type="file" accept=".csv,.tsv,.xlsx,text/csv,text/tab-separated-values,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" onChange={(event) => void previewFile(event)} disabled={Boolean(busy)} />
      </label>
      {busy === 'preview' ? <p role="status">Reading and previewing table…</p> : null}
      {dataError ? <p role="alert">{dataError}</p> : null}
      {preview ? <form onSubmit={(event) => void commit(event)}>
        <h4>Review {preview.profile.filename}</h4>
        <p>{preview.profile.row_count} rows · {preview.profile.columns.length} columns</p>
        {preview.profile.warnings?.map((warning, index) => <p className="field-data-warning" key={index}>{warning}</p>)}
        <TablePreview columns={preview.profile.columns} rows={previewTableRows} />
        <p>Choose exact field or year values when an export includes more than this field. Only matching rows will be saved.</p>
        {filters.map((filter, index) => <div className="field-data-filter" key={index}>
          <label>Filter column
            <select value={filter.column} onChange={(event) => setFilters((current) => current.map((item, position) => position === index ? { ...item, column: event.target.value } : item))}>
              <option value="">Choose column</option>{preview.profile.columns.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          </label>
          <label>Exact value <input value={filter.value} onChange={(event) => setFilters((current) => current.map((item, position) => position === index ? { ...item, value: event.target.value } : item))} /></label>
          <button type="button" onClick={() => setFilters((current) => current.filter((_, position) => position !== index))}>Remove filter</button>
        </div>)}
        <button type="button" onClick={() => setFilters((current) => [...current, { column: '', value: '' }])}>Add exact-value filter</button>
        <fieldset><legend>Record identity columns</legend>
          <p>Select columns that identify a row, such as a sample ID or date.</p>
          <div className="field-data-checks">{preview.profile.columns.map((name) => <label key={name}><input type="checkbox" checked={recordKey.includes(name)} onChange={(event) => setRecordKey((current) => event.target.checked ? [...current, name] : current.filter((item) => item !== name))} />{name}</label>)}</div>
        </fieldset>
        <div className="field-data-table-scroll"><table className="field-data-mapping">
          <caption>Review each column; aggregation starts at none.</caption>
          <thead><tr><th scope="col">Column</th><th scope="col">Label</th><th scope="col">Unit</th><th scope="col">Role</th><th scope="col">Value applies to</th><th scope="col">Aggregation</th><th scope="col">Evidence</th></tr></thead>
          <tbody>{columns.map((item) => <tr key={item.column}>
            <th scope="row">{item.column}</th>
            <td><input aria-label={`${item.column} label`} value={item.label} onChange={(event) => updateColumn(item.column, { label: event.target.value })} /></td>
            <td><input aria-label={`${item.column} unit`} value={item.unit || ''} placeholder="unknown" onChange={(event) => updateColumn(item.column, { unit: event.target.value || null })} /></td>
            <td><select aria-label={`${item.column} role`} value={item.role} onChange={(event) => updateColumn(item.column, { role: event.target.value as DataRole })}><option value="context">Context</option><option value="measurement">Measurement</option><option value="identifier">Identifier</option></select></td>
            <td><select aria-label={`${item.column} value scope`} value={item.value_scope} onChange={(event) => updateColumn(item.column, { value_scope: event.target.value as ValueScope })}><option value="unknown">Unknown</option><option value="record">Each record</option><option value="field_season">Whole field or season</option></select></td>
            <td><select aria-label={`${item.column} aggregation`} value={item.aggregation} onChange={(event) => updateColumn(item.column, { aggregation: event.target.value as Aggregation })}><option value="none">None</option><option value="mean" disabled={item.value_scope === 'field_season'}>Mean</option><option value="sum" disabled={item.value_scope !== 'record' || !recordKey.length}>Sum</option><option value="unique">Unique</option></select></td>
            <td><select aria-label={`${item.column} evidence role`} value={item.evidence_role} onChange={(event) => updateColumn(item.column, { evidence_role: event.target.value as EvidenceRole })}><option value="observation">Observation</option><option value="model_output">Model output</option><option value="interpretation">Interpretation</option><option value="regional_prior">Regional prior</option></select></td>
          </tr>)}</tbody>
        </table></div>
        <div className="field-data-source">
          <label>Source title <input required value={source.title} onChange={(event) => setSource({ ...source, title: event.target.value })} /></label>
          <label>Source URL (optional) <input type="url" value={source.url} onChange={(event) => setSource({ ...source, url: event.target.value })} /></label>
          <label>License (if known) <input value={source.license} onChange={(event) => setSource({ ...source, license: event.target.value })} /></label>
          <label>Citation (optional) <input value={source.citation} onChange={(event) => setSource({ ...source, citation: event.target.value })} /></label>
        </div>
        <button type="submit" disabled={busy !== '' || !source.title.trim()}>{busy === 'commit' ? 'Saving…' : 'Commit reviewed table'}</button>
      </form> : null}
    </section>
    <section aria-label="Committed field tables">
      <h3>Saved tables</h3>
      <p role="status">{importsState}</p>
      {imports.length ? <ul className="field-data-imports">{imports.map((item) => <li key={manifestId(item)}>
        <strong>{sourceSummary(item.source) || asText(item.filename) || manifestId(item)}</strong>
        <span>{asText(item.row_count)} rows · {asText(item.filename)}</span>
      </li>)}</ul> : null}
      {imports.length ? <form onSubmit={(event) => void runQuery(event)}>
        <label>Table <select value={selectedImport} onChange={(event) => { setSelectedImport(event.target.value); setQueryColumn(''); setQueryFilterColumn(''); setQueryFilterValue(''); setQueryResult(null) }}>{imports.map((item) => <option key={manifestId(item)} value={manifestId(item)}>{sourceSummary(item.source) || asText(item.filename) || manifestId(item)}</option>)}</select></label>
        <label>Query <select value={operation} onChange={(event) => { setOperation(event.target.value as QueryOperation); setQueryColumn(''); setQueryResult(null) }}><option value="rows">Rows</option><option value="count">Count</option><option value="mean">Mean</option><option value="sum">Sum</option><option value="unique">Unique</option></select></label>
        {operation !== 'count' ? <label>Column {operation === 'rows' ? '(optional)' : ''}<select value={queryColumn} onChange={(event) => setQueryColumn(event.target.value)}><option value="">{operation === 'rows' ? 'All columns' : 'Choose column'}</option>{mappedColumns.filter((name) => operation === 'rows' || selectedColumnSpecs.find((item) => item.column === name)?.aggregation === operation).map((name) => <option key={name} value={name}>{name}</option>)}</select></label> : null}
        <div className="field-data-filter"><label>Exact filter column (optional) <select value={queryFilterColumn} onChange={(event) => { setQueryFilterColumn(event.target.value); setQueryFilterValue('') }}><option value="">All saved rows</option>{mappedColumns.map((name) => <option key={name} value={name}>{name}</option>)}</select></label>
          {queryFilterColumn ? <label>Exact filter value <input value={queryFilterValue} onChange={(event) => setQueryFilterValue(event.target.value)} /></label> : null}</div>
        <button type="submit" disabled={busy !== '' || !selectedImport || (operation !== 'rows' && operation !== 'count' && !queryColumn) || Boolean(queryFilterColumn && !queryFilterValue)}>{busy === 'query' ? 'Querying…' : 'Run table query'}</button>
      </form> : null}
      {queryState ? <p role="status">{queryState}</p> : null}
      {queryResult ? <div className="field-data-query-result">
        <p>Last query: {asText(queryRecord.operation)} {asText(queryRecord.column)}</p>
        {queryValue !== undefined ? <p title={`Exact value: ${asText(queryValue)}`}><strong>Result:</strong> {queryValue === null ? 'No valid numeric values' : displayedValue}</p> : null}
        {queryTableRows.length ? <TablePreview columns={Object.keys(queryTableRows[0])} rows={queryTableRows} limit={25} /> : null}
        <p>Selected rows: {asText(queryRecord.selected_row_count ?? 'unknown')}{queryRecord.truncated ? ' · output truncated' : ''}{queryRecord.unit ? ` · ${asText(queryRecord.unit)}` : ''}{queryRecord.value_scope ? ` · ${asText(queryRecord.value_scope).replace(/_/g, ' ')} value` : ''}</p>
        {querySource ? <p><strong>Source:</strong> {sourceSummary(querySource)}</p> : null}
        {locatorLabels.length ? <details><summary>Source rows ({locatorLabels.length})</summary><p>{locatorLabels.slice(0, 25).join(' · ')}{locatorLabels.length > 25 ? ` · +${locatorLabels.length - 25} more` : ''}</p></details> : null}
        <p>Missing: {asText(queryRecord.missing_count ?? queryRecord.missing ?? 'unknown')} · Nonnumeric: {asText(queryRecord.invalid_count ?? queryRecord.nonnumeric_count ?? 'unknown')}</p>
        {onAskQuestion && receiptQuestion && !Object.keys(asObject(queryRecord.filters)).length ? <button type="button" onClick={() => onAskQuestion(receiptQuestion)}>Ask about this result</button> : null}
      </div> : null}
    </section>
  </div>
}

export default FieldDataPanel
