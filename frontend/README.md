# React cockpit

## Purpose and status

`frontend/` is the local-first farm and field React workspace. In **Farms**, expand a farm to see its fields, then select a field to focus the map. **Open field** shows its overview, imagery, soil and terrain, records, and tables in the left pane beside the same map. **Records** shows the season's activity. **Questions** provides field-scoped or general conversation beside a read-only field map. It is a client of the local FastAPI application; a rendered page does not prove the API, model, corpus, or adapters are ready. See the [workspace guide](../docs/public/operations/workspace.md) for the user flow.

## Dependency audit

Run `npm run test:audit` and `npm run audit:dependencies -- --report <new-json-path>`.
`dependency-audit-policy.json` currently carries **no active temporary exceptions** (`active_exception: null`), and `npm audit --audit-level=high --include=dev` passes cleanly. The gate checks production reachability independently of lockfile `dev` flags and rejects any unreviewed high/critical advisory, malformed/failed audit, or expired exception.

## Entry points and map

- `src/main.tsx` mounts the application, handles optional local `--field-lan` pairing (`localPairing.ts`), and registers the local PWA service worker (`pwa.ts`).
- `src/OpenAgronomyApp.tsx` is a thin shell owning hash routing (`#farms`, `#records`, `#analyze`, `#sources`, `#privacy`, `#about`; legacy `#fields`/`#field-editor` links route to `#farms`, legacy `#evidence` links route to `#analyze`) and top-level dialogs.
- `src/hooks/useRuntimeSession.ts`, `src/hooks/useFieldWorkspaceState.ts`, and `src/hooks/useTurnSubmission.ts` encapsulate runtime/session hydration, active field/map state, and turn submission invariants (turn-readiness binding, stale-preview rejection, dispatch-only operation UUIDs, session-refresh retry, and unsaved-context gating).
- `src/QuestionsWorkspace.tsx` (`QuestionsWorkspace.css`) owns `#analyze` (context toolbar, Conversation/Together/Map split, read-only field map + NASA POWER weather popover, conversation thread, and composer).
- `src/AnswerRendering.tsx`, `src/AnswerSourcesDialog.tsx` (`AnswerSourcesDialog.css`), `src/sseStream.ts`, and `src/agronomyAppTypes.ts` own answer markdown/origin rendering, per-turn **Sources & checks** inspection, SSE parsing, and shared workspace types/helpers.
- `src/SourcesPage.tsx` (`SourcesPage.css`), `src/SpatialPacksPanel.tsx` (`SpatialPacksPanel.css`), `src/CanadianKnowledgeCoveragePanel.tsx`, and `src/AdapterReadinessPanel.tsx` are the lazy-loaded data-management view (`#sources`, including `#sources?tab=packs` for managed offline map data packs, installed offline reference corpora/knowledge graphs, private session references, and public open-API connection status).
- `src/FarmWorkspace.tsx` (`FarmWorkspace.css`) owns farm scope and loading. `FarmDirectory.tsx` and `FarmFieldList.tsx` render the expandable directory. `FieldDossier.tsx` owns field detail; `FieldTechnicalDetails.tsx` renders readable boundary/revision and regional context summaries without raw JSON dumps.
- `src/design-tokens.css` defines shared design tokens; `WorkspaceShell.css` owns shell chrome, navigation, dialogs, and shared controls; feature stylesheets (`FarmWorkspace.css`, `QuestionsWorkspace.css`, `AnswerSourcesDialog.css`, `SourcesPage.css`, `InfoPages.css`, `FieldRecords.css`) own page layouts.
- `src/WorkspaceNavigation.tsx` owns the open desktop sidebar and native mobile navigation drawer.
- `src/ModelSettings.tsx` owns the anchored desktop model popover and native mobile model sheet; model choices and availability come from the API.
- `src/FieldSetupDialog.tsx` owns the name/location/review field wizard; `src/WorkspaceDialog.tsx` supplies accessible modal behavior.
- `src/MapPresentationControls.tsx` and `src/mapPresentation.ts` own synced map style/layer display preferences. `src/FieldMapInsights.tsx` renders lazy, on-demand analysis with independent geometry/source requests, compact coverage rows, and stale-request cancellation.
- `src/FarmRecords.tsx` owns the paginated record timeline and server-side type filters, including correction chains. `src/RecordEntryDialog.tsx` owns field-scoped entry, lab-report transcription, and durable drafts. `src/RecordDetails.tsx` supplies readable record provenance; `src/fieldLabels.ts` maps stored identifiers to presentation names.
- `src/FieldRecordTransfer.tsx` owns optional JSON export/import of append-only field records between local devices.
- `src/FieldImageryWorkspace.tsx`, `src/FieldImageryAnalyticsPanel.tsx`, and `src/FieldDataPanel.tsx` own satellite imagery analysis, scene discovery, and reviewed table intake. Point results require explicit sampling support in the server receipt.
- `src/api.ts` is the API client boundary; `src/types.ts` defines shared response shapes.
- `src/LeafletFieldMap.tsx` and `src/fieldGeometry.ts` render and validate pin, boundary, and imported-geometry interaction.
- `src/QuestionContextSummary.tsx` and `src/fieldRuntimeAvailability.ts` keep missing context/capability state explicit.
- `src/sourceCards.ts` formats per-turn answer sources, checks, and map evidence cards.
- `src/offlineDrafts.ts` and `src/offlineStorageRepair.ts` preserve unsent question drafts and quarantine unreadable local storage for explicit recovery.
- `src/OpenAgronomyInfoPages.tsx` (`InfoPages.css`) renders the local-first Privacy (with verified `.zip` Workspace backup & restore via `/api/workspace/backup` and `/api/workspace/restore`, plus lightweight JSON export via `/api/workspace/export`) and About views.

## Navigation and model settings

Farms, Records, and Questions are primary. Data management sits in the second navigation group; per-turn answer sources open inline via **Sources & checks** on each answer. Runtime status, Privacy, and About live in the navigation footer. Small windows use the same hierarchy in a navigation drawer.

Questions opens in Together on desktop and Conversation on smaller screens. A workspace without a field still has a browsable regional overview; it does not create field geometry or infer a location. Map-only and conversation-only views remain available. On mobile, the explicit Map control preserves the question draft while giving GIS the full content width.

While the server checks calculation support for the current draft, the notice shows a pending check rather than requiring model setup. Ask remains gated by the current request's validated response; delayed responses for an older draft cannot qualify the new question. During submission, execution progress describes the accepted question; calculation and model notices return for the next draft after that request finishes. While field context is loading, being saved, or has unsaved changes, the workspace's own loading/save guidance takes priority over model setup advice. Ask still requires saved context and a current readiness check.

Model opens above the entire desktop composer, with technical details available separately. On mobile it opens a native modal sheet. Native dialogs contain focus and restore it when closed; desktop popovers dismiss on Escape, outside interaction, and workspace changes. Unknown availability remains unreported rather than being labelled ready. Selection changes only the next question and does not rewrite previous answer lineage.

## Inputs and outputs

Inputs are API responses, user-entered questions/field records, map geometry, permitted attachments, and browser-local draft state. Outputs are API requests, progressive answer/trace UI, offline drafts, and explicit readiness/error states.

The compact next-question context shows missing location and unsaved edits, with crop, region, and provenance behind a disclosure. Changed crop, region, jurisdiction, concern, or location on a saved server field must be acknowledged by a save before asking. Prior answers retain their own context receipts. Runtime and retained-request diagnostics remain available under **Runtime & request details**; blocked runtime/model states expand visibly. Starter actions populate and focus the question without submitting it. Answers, their safety boundaries, and **Sources & checks** remain visible.

Saved conversation choices show local date and time, strip raw internal dataset IDs from auto-generated titles, and support inline **Rename** and **Archive** (`PATCH /api/sessions/{session_id}`); identical labels receive a chat number so each saved conversation remains distinguishable.

General questions do not require a fabricated field. The field wizard requires a name and a reviewed drawn or imported polygon boundary; crop and region remain optional. Legacy saved points and data-only fields remain readable without inventing boundaries. Imported geometry is reviewed before persistence. Regional overlays and calculated polygon area are labelled context/estimates, never field measurements.

If the user switches fields, selects another saved conversation, or starts a new chat while an answer stream is pending, late progress and answer events cannot overwrite the new view. The original request may still complete on the server; reopening its saved conversation refreshes the persisted turn. After an interrupted stream, the question remains in the composer. Submitting the unchanged request refreshes the session first and reuses its operation ID, so the server can return the same saved turn instead of creating a duplicate.

## Invariants

- Never present map context as sampled field truth.
- Display source, status, timing, assumptions, missing inputs, and boundaries without hiding the direct answer.
- Sanitize rendered content; never execute model-provided markup or URLs.
- Keep keyboard, contrast, responsive, and low-bandwidth behavior testable.
- Treat browser storage as local convenience, not durable server confirmation.
- Offline drafts must not be shown as synced until acknowledged by the API.
- Keep private-reference inspection separate from governed shared-corpus ingestion; a browser upload cannot silently activate a runtime source.

## Imagery sampling

Saved, unchanged points default to **Pixel at location**. **Area around location** reveals an explicit 15–1,500 m sampling radius (60 m is suggested only after that choice). Neither mode invents a field boundary or acreage. Older runtimes without advertised point sampling support retain polygon-only imagery controls.

Analysis labels and authenticated previews follow the returned sampling metadata: point modes show sample area, valid sample fraction, and QA-valid pixel counts. A QA-valid pixel can still have an undefined index; null remains unknown. Point success without matching scope/radius/original-point metadata is rejected before displaying indices or fetching a preview.

## Configuration

`VITE_API_TARGET` controls the Vite development proxy target and defaults to `http://127.0.0.1:8000`.

## Validation

Development and tests require Node 24 LTS. Product code retains its ES2020 browser contract; Node-hosted tests have a separate ES2022 typecheck.

```bash
cd frontend
npm ci
npm run typecheck
npm test
npm run build
npm run test:audit
npm run test:licenses
```

## Failure modes

Expected states include API unavailable, model setup required, field context incomplete, adapter blocked/offline, stale local draft, invalid geometry, upload rejected, and stream interrupted. Preserve the user's input and actionable recovery information where safe.

### Timeline record entry and recovery

`RecordEntryDialog` posts an atomic bundle to `/api/fields/{id}/records`. Native inputs lock during dispatch and while its outcome is unconfirmed. The form persists the exact event JSON and operation UUID before sending; **Retry saved request**, including after closing and reopening the same entry or correction, replays those bytes with the same UUID. A superseded original with an unresolved correction draft offers **Resume record save**; this opens recovery only, never a new correction of that superseded target. It verifies the acknowledgement's status, record count, distinct IDs, field, and submitted content before clearing a draft. Only a definite first HTTP 422 releases that attempt for editing; a later 422 following uncertainty does not establish that the original request failed.

Production builds precache the shell and every emitted JavaScript/CSS dependency as one versioned build. A failed download cannot activate a partial build; the previous build remains cached for open tabs. Private API routes bypass the service worker.

Map and deferred panel failures stay inside the affected view. **Retry** attempts the import again without clearing the surrounding conversation or field draft. **Check connection** checks `/api/health` at the current browser address before offering an explicit reload choice.

## Farm cockpit

`#farms` holds the expandable farm list, map, and field details. `FarmWorkspace` owns field selection, search, filters, and season scope. A field link with `view=map` selects it on the map. Field detail links, including older `#fields` and `#field-editor` links, open in Farms with their field, season, and detail section intact. `FieldDossier` owns field tabs, `FarmRecords` owns idempotent grouped intake, and `FieldImportDialog` uses server-retained previews and commits. `#analyze` is the Questions view. Farm grouping is not an independent authorization boundary.
