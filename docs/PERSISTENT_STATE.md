# P5.6 — Persistent state and recovery

## Deployment

SQLite already shares source cache, operational and event acquisition journals and AI quota counters across sessions using the same state file. Public cache hydration uses existing validators and original acquisition dates. The dedicated IIP page now also opens the exact current cached edition without an API call and retains recorded refresh failure. A new session is not a new successful provider check.

Every app route starts the common operational coordinator once per resolved SQLite path and process. It schedules the existing source lanes, waits for their completion, and checks for eligible work again after 60 seconds. The coordinator keeps running while the Streamlit process is alive, including after the initiating browser session closes. Existing request TTLs, provider embargoes, historical coverage and retry clocks determine which APIs are called. Restarting with the same persistent database resumes from those checkpoints.

Initial history recovery fills missing source windows. Complete older monthly SRG copies are reused, while routine refresh covers the recent revision tail. Validated bulk-flow editions also enter the existing bounded ENTSOG revision table for prospective documentary comparisons. Current map values retain their own source timestamps and qualification. Audit and Piombino exports generated with a frozen Panoramica capture carry its snapshot ID and capture time.

The shared ENTSOG intake also acquires the seven existing operational indicators in groups of up to eight verified directions for one gas day. It prioritizes the selected overview day and then the latest closed day, before ordinary SRG and point-history work. Flow-only and all-indicator raw responses have distinct cache keys and reuse the same parser, loaders, observations, revision table and projection. N/A values and original capacity intervals survive normalization. Multi-point pagination remains under review even when the numeric grid is available.

For durability across host/container replacement, configure GASOPS_STATE_DIR to a private, persistent, locally mounted filesystem. Do not mount an ordinary network filesystem with unsupported SQLite locking; use one writer deployment per database. Default .gasops is local storage, not proof of durable hosting. Streamlit Community Cloud's local filesystem must not be assumed to survive replacement. Setting a path there does not create a durable volume. A durable host/volume or independently authorized backup destination is an operator deployment decision; this PR provisions neither.

No automatic remote upload, new provider integration, retention-policy change or new persistence of GME/Terna session data, uploaded PDFs, Jarvis, prompts or visitor-specific records. Existing private Terna collector and public warehouse remain separate databases, not covered by this state.sqlite3 backup. Review applicable provider terms and data retention before moving data. Never put backups in GitHub or public artifacts.

## Private backup and restore drill

On the machine running the app, use a private directory on a separate persistent disk, with sufficient free space. Existing state DB may contain private analysis runs and authenticated-source cache; treat it as confidential. No credentials are added by the tool. A backup can contain existing sensitive data; store with restricted permissions and encryption at rest.

    mkdir -p -m 700 /private/backups
    python -m gasops_app.state_backup backup --confirm-private --output /private/backups/gasops-state-20261129.sqlite3

The default source is GASOPS_STATE_DIR/state.sqlite3 or .gasops/state.sqlite3; --source overrides it. SQLite online backup captures a consistent database including committed WAL content. The tool checks integrity, foreign keys and required tables, publishes exclusively (no overwrite), and prints a private manifest of SHA-256, byte count and table counts. Store the hash separately in a trusted location; it detects changes, not authenticity. Requires a local filesystem supporting hard links; if unsupported it fails rather than publishing an incomplete copy. The online copy has a 60-second progress deadline; the integrity check may take additional time.

Restore into a *new* directory first; use the backup hash from the previous command:

    mkdir -p -m 700 /private/restore-drill
    python -m gasops_app.state_backup restore --confirm-private --source /private/backups/gasops-state-20261129.sqlite3 --sha256 HASH --output /private/restore-drill/state.sqlite3

Check the manifest and open the restored DB in an isolated test deployment with networking disabled or credentials removed; compare source dates and quotas. To switch production, stop the app and point GASOPS_STATE_DIR to the new directory, retaining the original for rollback. Never overwrite an active SQLite file or copy its raw main file alone while a writer is running. The CLI never switches the active deployment. No automated backup schedule or public download.

Offline tests cover committed WAL content, restart/reopen, quota preservation, hash mismatch, malformed schema, missing source, no consent, existing destination/sidecar, and IIP cache hydration with recorded failure. Production volume, backup location, access control, real restore and durability across cloud rebuild are not verified.

## P0.55 — SRG cold start after reboot

An empty or unreadable SRG bundle is not proof of database deletion: compare the previous export, journal and deployment storage. The existing bounded historical batch (at most six windows) now runs first on cold start, before ordinary ENTSOG network tasks, only when already eligible. With a readable SRG bundle the previous ordering remains unchanged. The same worker, cooldown, backoff and provider embargo remain in force; no new parallel requests.

The forecast JSON adds `history_recovery.storage` (configured-directory flag, readable bundle, journal presence, explicitly unverified durability) and `history_recovery.ordinary_srg` (latest ordinary request and bounded failed-day evidence, not historical batch counts). No filesystem path, raw response or credential is exported in these fields. A cold report remains unavailable; no synthetic substitute is used.

After deploy, download a report once the existing acquisition cycle has been evaluated. Compare the historical batch and ordinary request diagnostics separately. If a durable state directory is needed, provision a private locally mounted persistent volume as described above; setting an environment variable on ephemeral hosting is insufficient. A real reboot/restore drill with the original database is still required. No cloud storage or remote backup is provisioned by this change.
