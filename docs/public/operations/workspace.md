# Use the field workspace

The workspace opens in **Farms**. Expand a farm or **Unassigned fields**, then select a field to zoom the map to its saved polygon boundary (or legacy saved point). Choose **Open field** to replace the farm list with the field details and keep the same map on the right. **Back to farms** restores the selected field and your filters. **Records** shows dated activity, **Questions** keeps general or single-field conversations with risk-tiered live token streaming, **Data management** holds offline Spatial Data Packs and private references, and **Privacy** provides full `.zip` workspace backup and restore. Per-turn evidence opens inline through **Sources & checks** on each answer (there is no separate Evidence sidebar tab). A loaded page does not establish model or provider readiness.

## Farms, seasons and field summaries

Create a farm with a name and expand it to add a field or import reviewed boundaries into it. Existing fields remain unassigned until you group them. Expand a farm and select **Manage farm** to rename it or archive it after moving its fields. Expand an archived farm to restore it through **Manage farm**.

New field setup saves a crop against the season shown in the form. A field's current-season crop is confirmed separately from older undated crop entries. Select the season and use **Confirm crop & season**. Unknown crop stays unknown. Fields without locations remain available for records and questions. Points do not count toward boundary acreage. Combined area excludes overlaps and identifies fields with unknown area.

The overview reads retained summaries. **Refresh sources** explicitly requests bounded weather, mapped soil, historical crop cover and imagery discovery. Connected requests send the saved location/boundary to the relevant public services; offline mode keeps external calls blocked. Each result retains its source, dates, coverage and freshness. Failed checks remain distinct from no matches, with prior successful results labeled separately. Country-specific checks require a confirmed jurisdiction. When the `field-location-v1` Spatial Data Pack is installed (via **Data management → Map data packs**), the backend resolves country, province or state, and municipality or county locally from the saved polygon so you can confirm the field's administrative location offline in one click. Open **Sources & boundary details** for the map sources. If the field crosses a boundary, the app shows the levels it can resolve. See [offline data setup](offline-data-setup.md) or [field services setup](local-browser-setup.md#field-location-and-imagery) to install the pack.

**Soil & terrain** shows the retained mapped-soil check and its source details. Use
**Refresh mapped soil** to check that source on its own.

Use **Add another crop** to record an intercrop mixture, crops grown in sequence, or crops in separate parts of a field. Each crop retains its cultivar. Dates describe the season as a whole; the record does not establish crop shares, per-crop dates or spatial allocation.

Historical crop cover uses [USDA NASS CroplandCROS](https://croplandcros.scinet.usda.gov/) for the contiguous United States and Hawaii, and the [AAFC Annual Crop Inventory](https://agriculture.canada.ca/imagery-images/rest/services/annual_crop_inventory) for Canada. AAFC used 56 m data for the Prairie provinces in 2009 and 2010 and 30 m data from 2011 onward. Each year is resolved separately. By default the US check requests the latest three advertised years and the Canadian check requests the latest advertised year. The classification year may precede the selected farming season. A point-only lookup reports one map class without a field percentage. Each annual fetch is limited to roughly one million grid cells. If a year exceeds the limit at its published resolution, the result reports that year separately and keeps any other usable years.

For a saved boundary, the backend requests raw categorical pixels with nearest-neighbor resampling at the published resolution on an equal-area grid. Shares use the portion of each pixel inside the boundary, including all parts and excluding holes. They use the whole boundary as the denominator, including areas the source could not classify. The overview reports one dominant mapped class only when it covers strictly more than 80% of the boundary. It preserves the other mapped classes and reports mixed cover when enough area is classified but no class exceeds the threshold. If missing area could change the result, check coverage before interpreting the mix.

For mixed cover, confirm the boundary and year, then compare the mapped classes with planting, harvest or scouting records. Adjacent vegetation, edge pixels and classification errors can also produce multiple classes. If records confirm multiple crops, use **Add another crop** to record whether they were mixed, sequential or in separate areas. Crop-cover results never update the confirmed season record. Previous point-sample results are labeled out of date and can be refreshed.

Field and season changes use revision checks. A conflicting edit asks for a reload. Geometry changes leave old context and imagery tied to their original revision.

## Boundary intake and editing

New fields require a polygon boundary—drawn on the map, entered as coordinates, or imported from `.geojson`, `.json`, `.zip`, or `.gpkg` (pin-only creation is retired; legacy saved points remain readable for records and questions without inventing boundaries or acreage). **Import fields** previews multiple GeoJSON, zipped shapefile or GeoPackage features. Review labels, source attributes, CRS and selected geometries before saving. Duplicate boundaries are identified; a retried save reuses its original result. Holes and multipart boundaries are retained. Imported crop attributes do not become confirmed crop seasons.

The inline polygon boundary editor (**Edit boundary**) lets you drag corners directly on the map or edit named vertices with the keyboard. Multipart edits select a part and outer ring or hole; other components remain intact. Undo/redo operates on the draft. Save validates geometry and retains the earlier revision; Cancel restores the previous boundary. A wide map explains that detailed regional layers require zooming in instead of repeating invalid requests.

## Imagery and records

In **Imagery**, enter the season dates and choose **Analyze**. Planetary Computer searches the harmonized Sentinel-2 and Landsat collections together and filters out scenes with more than 70% catalog cloud or missing cloud metadata. The app reads the catalog pages once, then chips up to three scenes at a time using the returned asset references. Field cloud comes from the HLS Fmask pixels intersecting the saved boundary. The app shows usable coverage separately because cloud shadow, snow or ice, and other exclusions can leave less usable area than the cloud percentage suggests.

Charts and **Acquisition** show images with supported NDVI or NDMI and more than 60% usable coverage after masking. The app applies the same limit when you reopen a saved analysis. Each plot fits its y-axis to the observed values. The dotted line connects the mean of usable acquisitions for each day (UTC). Hover over a point or focus it with the keyboard to see its value. Select a point to load its index on the field map. **Preview image** displays true color. Partial field coverage can produce observations over different portions of the field on different dates. The series uses a single field polygon or the containing pixel for a saved point. A range with more than 320 candidates needs shorter dates.

Install the optional isolated imagery worker and configure its private cache before processing. See [local browser setup](local-browser-setup.md#field-location-and-imagery). HLS uses `requirements-imagery.txt`. The separate Sentinel-2 C1 polygon workflow also needs the dependencies in `requirements-geospatial.txt`. Configure `AGRONOMY_AGENT_IMAGERY_PYTHON` and a private `AGRONOMY_AGENT_IMAGERY_CACHE_ROOT` outside the checkout. Setup checks distinguish dependency health from live pixel access. Jobs survive navigation. An interrupted series can be run again and reuses intact cached results. Cancellation stops scheduling further scenes. Up to three in-flight reads can finish and populate the cache.

Analyses retain provider, exact scene, boundary revision, masks and index support. The map displays a colour scale for each index. The NDVI scale runs from purple at −1 through olive at 0 to green at +1. The display uses nearest-neighbour reprojection and numerical statistics stay on the processing grid. Historical results remain labeled for their original boundary. Positive pixel support does not establish representative crop conditions, diagnosis or action authority. **Save to records** keeps a dated reference. **Ask about this analysis** attaches
the exact retained analysis to a field question. Under **Sources & checks** the
answer shows the capture date, boundary status, quality-checked area and area
behind each index value. The attachment can be removed from the draft. An
offline question can use an intact local analysis.

Field scouting can proceed while imagery is unavailable or its quality checks
are incomplete. Those checks limit what you can infer from the imagery; they do
not replace direct observations of affected and nearby normal areas.

**Add to field** captures observations, operations, notes, outcomes or multi-analyte soil-report transcriptions. Sample metadata is shared across analytes; method, units and depth stay explicit. Drafts remain on this device until acknowledged. A transport retry does not duplicate the record. Corrections preserve originals. Transcription does not imply the original report was uploaded; retain structured originals through Data tables and keep their provenance separate.

![Compact general chat and calculator example, with no field selected](../assets/workspace.png)

The image is an earlier question-view capture and shows a compact general chat and calculator example using synthetic inputs. No field is selected and no personal field data is shown.

![Condensed workspace demo of a general question and calculator flow](../assets/workspace-demo.gif)

The demo shortens pauses between steps for viewing; its timing is not a measure of model or API latency.

## Ask a question

Open **Questions** and type a general question. A field is optional: the app must not invent a crop, location, soil test, or measurement to make a general question look field-specific. Turns use risk-tiered live SSE token streaming: `low` and `medium` risk turns stream tokens live as the local model generates them, while `high` and `regulated` turns hold output until answer verification finishes. If the local runtime is unavailable, the text remains a device-local draft; sending it later requires a working API. A saved answer shows source cards, tool use, missing inputs, and a trace inline through **Sources & checks**. These records show what the system did, not that its answer is correct.

On the connected local runtime, **Model settings** offers verified GGUF downloads for Gemma 4 E2B and Gemma 4 E4B (served by the backend-managed localhost `llama-server` sidecar), as well as any user drop-in `.gguf` files placed in the app-data `models/` folder or an external OpenAI-compatible server configured via `AGRONOMY_LLM_BASE_URL` (such as Ollama or LM Studio). Use the download button next to a catalog model, then select it when its status is **Ready on this device**.

After restarting the local API, use **Retry local runtime**. Recovery reloads
saved fields, conversations, and model settings before enabling questions, while
preserving the unsent draft. A delayed recovery does not replace a newer field or
chat selection. Device-only field notes remain on the device.

With a working API, supported unit conversions, validated tank-coverage,
nitrogen-product field totals, supplied seed totals, daily growing degree-days,
soil-water-storage calculations, and calculator
requests that need a missing input can proceed
without a ready model. Tank coverage uses your supplied tank volume and
application volume per hectare; it does not select an application rate. Supplied
unusable volume must be smaller than tank volume; conflicting values for unusable
volume need clarification. The app checks the current question, saved field and conversation
before sending. Ordinary answers need the selected model. Other complete
calculations still require model readiness until their input-validation path is
qualified; a detected calculator intent alone does not establish readiness.
Save field edits before asking.

For example, calculating a hypothetical 40 kg N/ha over 24 hectares from a
46% nitrogen product returns 2,086.957 kg of product. Converting a uniform
30 cm soil layer at 0.24 m³/m³ water content returns 72 mm of total stored
water. The water result also identifies the additional information needed for
plant-available water. These calculations preserve the supplied scenario and
provide no field application or irrigation recommendation.

Select a field when its known details matter to the question. Field observations and soil tests are user records; map intersections and provider data are separate contextual inputs. If a field is incomplete, leave unknowns blank and ask a bounded question. A model answer should not turn an unknown into a zero, a pass, or a prescription.

When comparing wet forage yields, use dry matter on common mass and harvested-area
units. Use wet-basis moisture as a fraction of the reported mass. Leave missing
moisture measurements explicit. [Penn State Extension pasture yield](https://extension.psu.edu/determining-pasture-yield)

Questions about the immediate boundaries of a reported pesticide spill get
fixed exposure and reporting guidance. It covers what to report and when to
contact local emergency services, a poison centre, or the spill-response
authority. Follow the responders' incident-specific instructions.
[Health Canada pesticide incident reporting](https://www.canada.ca/en/health-canada/services/consumer-product-safety/pesticides-pest-management/public/protecting-your-health-environment/report-pesticide-incident.html)

## Continue a saved conversation

Use **Saved conversations** to reopen a general chat or a chat for the selected
field. **New chat** starts a separate conversation in that scope. Select the
field to find its other conversations. Changing a conversation's field requires
a new chat; previous answers remain attached to their original context.

For a daily growing degree-day question with both Celsius temperature extremes
already supplied, reply with the missing base, such as **“Base 10 C.”** The
assistant reuses the temperatures from the immediately preceding question in
the same conversation. A new question or different units need their own inputs.

For a complete calculation request with one numeric input, a follow-up such as
“What about 200 instead?” can reuse the operation and units from your previous
question. Explicit new questions take precedence. Restate the operation and
units when the reference is ambiguous; prior assistant answers are not a source
of calculation inputs or field evidence.
The current tool recomputes the result from your inputs; this does not certify
that a previous model answer was correct or even completed successfully.

The complete transcript stays in local storage. Each model request includes only
a bounded recent window. Earlier user statements are unverified reports and
previous model answers are continuity context, never source evidence. Rejected
answers are excluded; feedback corrections remain labelled as human reports.
Older omitted details may need to be stated again. Save durable observations and
soil tests as field records so they remain available independently of chat.

The **Last request** indicator shows input context and measured model decode
speed. Hover, focus, or open **Details** for the operating budget, reserved output,
omitted history, prompt-processing speed and cache status. Counts are labelled
exact, estimated or unavailable. The operating budget is distinct from the
model's declared maximum. These are saved measurements, not a live typing rate
or a prediction for the next question. Model-free answers can have no token rate.

## Map and connected sources

The Questions view opens **Together** on desktop, with equal space for conversation and the map. Use
**Conversation** or **Map** to give the current task more room. Smaller windows
keep both controls visible and show one workspace at a time, preserving the
question draft. The map can scroll with the page so its field details remain
accessible. An unlocated workspace starts with a regional overview and explicit
**No location selected** status; browsing does not select or save a field.
Set-field and weather menus close when you click elsewhere, press Escape, or
change views.

Use **Model** beside the question to choose the next answer model. Desktop opens a
popover above the question; mobile opens a sheet with **Done**. Model availability
comes from the local runtime and stays unknown when it cannot be checked.
**Technical details** shows the exact model ID and configured answer limit.
Changing the model preserves the draft and earlier answers retain their original
model identity.

Connected mode loads public imagery and regional context. Source checks may send
a point, map bounds, or a field boundary to the selected provider. Map browsing is
separate from the source receipts retained with an answer. The Privacy view explains
these boundaries.

Use the weather control to request NASA POWER observations for the field location.
The summary reports published observation dates and coverage for each metric.
Recent NASA POWER windows can be partial because observations lag the requested dates. A partial total is not a full-window total; missing values are not
zero rainfall. **Sources & checks** preserves these limits with the saved answer.
A missing public-knowledge readiness report remains unavailable, even when other
online providers work.

## Map explorer and field insights

Open **Map & layers** on the map to choose **Satellite**, **Streets**, or **Simple**.
The choice preserves the current view and boundary. Satellite uses Esri imagery;
Streets uses OpenStreetMap. Simple removes external basemap tiles so the boundary
and selected context remain easy to read. In offline mode only Simple and installed
context layers are available. Style and layer preferences stay in this browser.

Choose up to four context layers. The color keys identify the visible overlays;
**Layer shading** adjusts their prominence. An information button opens a layer's
source and limitations. Uninstalled layers stay in a collapsed list. Tooltips name
the mapped zone; a click opens its source. Missing source responses are distinct
from a valid result with no match. These display controls do not change the field
record or the source checks attached to an earlier answer.

**Field insights** opens a compact analysis of the current saved boundary or
example. Area, boundary length, and a location inside the shape are computed
without a model. Boundary measurements appear independently of slower map-source
lookups. The hectare/acre switch changes display units only. **Boundary details**
contains the location and calculation method. If recorded
acreage differs materially from the computed boundary area, both are labelled;
neither overwrites the other. Pins have a location but no inferred area.

For selected context layers, coverage clips the source polygons and measures
ellipsoidal area using the same longitude/latitude edges as GeoJSON clipping.
Boundary length uses geodesic segments.
A layer's overall coverage uses the union of its source shapes; individual named
zones may overlap, so their percentages need not add to 100%. Empty matches are
collapsed; unavailable, partial, offline, and uninstalled states remain explicit.
Open a coverage row for the zone breakdown, area, source, and method.
Partial-source warnings remain visible even while that detail is closed.
Generalized or historical mapping remains context rather than a field survey,
soil test, crop observation, or recommendation.

New native and container installations include `pyproj` and `shapely`. Existing
environments should refresh their supported requirements to enable analysis;
without those libraries the API reports unavailable. Optional soil-map packs are
still separate. Field insights accepts the same 10,000-position boundary limit
as import, with up to four selected layers and a 1 MiB JSON request. It preserves
holes and multipart boundaries and rejects invalid or antimeridian-crossing
geometry. For verified local packs, it searches the envelope of each parcel and
checks every distinct candidate against the exact field boundary. Map preview
limits and the number of displayed zone rows do not cut off coverage. Local
map calculations run one at a time on each server instance and stay pending
while the dialog is open. Online providers can have extent and page limits,
so an incomplete provider response leaves total coverage unknown.

Basemap tiles load only for the visible map; the app does not prefetch or package
them for offline use. Keep provider attribution visible. OpenStreetMap service use
follows its [tile usage policy](https://operations.osmfoundation.org/policies/tiles/);
Esri imagery credits follow the [provider's current service metadata](https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer).

## Add and manage a field

1. In **Farms**, expand the farm if you want to assign the field to it, then select **Add field**. Enter a field name. Crop, region, and province are optional. You can choose to reuse the region from a previous field.
2. Draw a polygon boundary, enter boundary coordinates, or import a polygon from `.geojson`, `.json`, `.zip`, or `.gpkg`. For files with multiple features, choose the intended field. The map checks supplied geometry before save.
3. Review the supplied details and any imported provenance note, then save. A polygon-derived acreage is an estimate. Legacy saved points and data-only fields remain usable for records and questions without inventing boundaries or acreage.

Select a field in **Farms** and choose **Open field** to access its **Overview**, **Imagery**, **Soil & terrain**, **Records**, and **Data tables**. Use **Edit field** to change saved details or edit the polygon boundary inline and open the detailed map context. A browser draft is not a persisted record until the API confirms it.

**Add record** opens a field-scoped entry form; **Correct** beside an existing
record preselects it for an append-only correction. The original remains in the
timeline. Choose **Soil sample / report** to transcribe measurements with explicit
value, unit, method, depth and sample ID. Keep the original lab report separately.
Enter observation and sampling dates only when known; recording time does not
supply a missing observation date.

Inputs lock while saving. If the outcome is unconfirmed, **Retry saved request**
resends the exact captured request with its original identity; it recovers an
already saved record without appending a duplicate. Closing keeps the draft;
reopen **Add record** or the same **Correct** form to recover it. If a
correction already reached the server, **Resume record save** beside its
replaced original reopens that captured request for confirmation. Resolve that
request before editing or starting another record. A confirmed save clears the
draft only after its response matches the submitted records. If an earlier app
version accepted later edits, confirmation keeps them for a new explicit save.
A definite first validation rejection permits editing; an uncertain save remains
locked for recovery. Storage failures or another window’s changed draft block
dispatch or clearing instead of replacing that stored version. Keep this device’s
unconfirmed requests private; browser-local drafts are not persisted records
until the API confirms them.

The timeline shows concise summaries. Open **Record details** for capture and
measurement metadata, or expand an answer for its full text and provenance.
**Show more** reveals older loaded records without replacing the current view.

Deletion is explicit. The field library can remove the selected field record while historical answer records remain retained by the server; review the confirmation carefully. No map class, graph edge, or regional statistic replaces a representative soil sample or field observation.

## Add a private reference or governed source

The **Data** view can inspect a private PDF, plain-text, Markdown, or JSON reference for the current browser session. The inspect route accepts up to 5 MB for PDF and 1 MB for text formats. It reports low-text PDFs as blocked rather than silently applying OCR. Parsed chunks are unverified context and are not retained by that inspection route or made training-eligible. Clear the browser session when that context is no longer needed.

Boundary import is a separate field-geometry path. An imported field file does not become a retrieval source. Attached images and workspace data sources have their own API/storage and job states; availability depends on the configured backend and authority. The current **Data** view presents private references, Canadian knowledge coverage, and adapter diagnostics. Governed repository ingestion is an operator workflow, not a one-click promotion from this view.

To add material to the shared runtime corpus, start from a publisher/source receipt with exact bytes or URL, date, rights, jurisdiction, and hashes. Use the relevant deterministic ingestion/build script, validate row-level lineage, update the runtime policy and active profile only after review, and run corpus/retrieval and leakage gates. See [knowledge and data governance](../knowledge-and-data.md), [source admission](canada-offline-source-admission.md), and [customizing the harness](../developer/customizing-the-harness.md). Evaluation cases and answers never enter retrieval or training.

## Offline, backups, and limits

The local GGUF model, admitted BM25F + KG corpus, calculations, and SQLite field history run without internet access once provisioned. Weather, current product metadata, regulations, and other live adapters depend on network/provider/credential availability and report an unavailable state when blocked. Optional Prairie Detailed Soil Survey and offline administrative location layers install from **Data management → Map data packs** into app-managed Spatial Data Packs (see [offline data setup](offline-data-setup.md)); a missing pack is reported as `not_installed`.

To back up or move your local workspace, open **Privacy → Workspace backup & restore**:

- **Download backup (.zip)** (`POST /api/workspace/backup`) packages a verified, crash-safe snapshot of your local SQLite database and workspace artifacts into a single `.zip` archive.
- **Restore from backup (.zip)** (`POST /api/workspace/restore`) validates archive integrity and artifact hashes before staging a restore, then asks you to confirm **Replace workspace & restore** before swapping your local workspace state.

Use **Sources & checks** on any answer to inspect retrieved sources, tool checks, lineage, and trace boundaries. Receipts verify application-level linkage, not independent correctness or current regulatory authority. Confirm current labels and regulations and seek qualified local review before high-consequence decisions.

## Guided setup

![Creating a synthetic field with only a name and optional crop](../assets/field-setup.jpg)

This is an actual local browser capture using synthetic demonstration entries. No personal field record is shown.

### Recover an interrupted record save

Reopen the field in the original signed-in account and reopen **Add record** or the same **Correct** form (or select **Resume record save** beside a replaced original), then choose **Retry saved request**. It retries the saved request identity and confirms the original event, including after another tab has already confirmed it. Starting a new record is a distinct save, even when its text matches an earlier record.

A first attempt rejected by validation permits editing before starting a new save; an uncertain save remains locked until confirmed or resolved against the timeline. Changing accounts will not replay another account's pending request. Older unscoped requests remain preserved for manual review in their original account.

Use a supported secure browser with persistent storage and Web Locks. If safe storage is unavailable, saves are blocked before dispatch. Retain a full `.zip` workspace backup from **Privacy**: moving only field records between devices does not move browser-local retry receipts. Browser-local data is readable to someone with access to the browser profile.

### Seed establishment calculations

For seed mass, supply the target population and thousand-kernel weight, then
state what the survival percentage measures. **Overall emergence** means plants
established per seed sown and already includes germination. **Post-germination
survival** needs the laboratory germination percentage as a separate factor.
The answer records the basis and shows the effective established fraction.
Unqualified survival or mortality prompts a denominator clarification. A complete
supplied-input calculation can run without a model; it does not choose a target
stand or estimate field establishment.

When only the denominator is missing, reply **“All seeds sown”** or **“Only
germinated seeds”** in the same chat. If the latter leaves laboratory germination
missing, a next reply such as **“Germination is 96%”** completes the calculation.
These short replies use the adjacent saved user requests and can run without a
model. A changed topic, unavailable history or other missing quantities requires
a complete request or the model; assistant answers never supply the operands.
