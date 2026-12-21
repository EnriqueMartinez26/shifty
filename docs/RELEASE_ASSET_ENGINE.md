# Release asset engine

The release asset helper is inert: production deployment, Compose, and Nginx do
not call it. These commands do not activate asset retention.

## Build identity

`bash scripts/release-assets.sh release-id SOURCE_SHA IMAGE_ID OCI_REF`
derives a deterministic build ID from the complete lowercase Git SHA, Docker
image config ID, and an explicit registry/repository reference pinned by an
OCI `sha256` digest. Tags are not immutable identities. This command validates
the identity's format; it does not inspect an image or prove that the image and
reference belong together.

## Manifest inspection

`bash scripts/release-assets.sh identity STORE RELEASE_ID` verifies the manifest
and its assets before printing the recorded identity. `verify STORE RELEASE_ID`
checks integrity alone; to verify a v2 build against a selected artifact, pass
both its `IMAGE_ID` and digest-pinned `OCI_REF` after the release ID. A v1 legacy
manifest can be checked against an image ID, but it cannot attest an OCI
reference that it does not record. Inspection does not publish or modify files.

## Immutable import

`bash scripts/release-assets.sh import-build STORE SOURCE_SHA IMAGE_ID OCI_REF ASSET_DIR [MIN_FREE_BYTES]`
validates the identity and source inventory, then serializes publication with
the store lock. A source SHA may be reused only with the same complete inventory
of paths, sizes, and hashes. Existing public paths are shared only when their
bytes match; a conflicting path is never overwritten. After collision checks and
before creating directories, copying payload, or publishing the manifest,
`import-build` checks free space under the store lock against only truly new
payload bytes plus the caller-supplied reserve (`MIN_FREE_BYTES` or
`RELEASE_ASSET_MIN_FREE_BYTES`, defaulting to `0`). Staging and public paths
share one hardlinked file, so new payload is counted once. An identical verified
retry returns early without requiring duplicate space. Low space fails closed
without deleting existing releases. Post-check write failures remove only files
and empty subdirectories created by that attempt, never publishing a manifest
for partial content. Import fails closed if the store contains a legacy manifest
without a recorded source SHA: its inventory cannot be reliably associated with
a source revision.

## Advisory capacity preflight

`bash scripts/release-assets.sh capacity STORE MIN_FREE_BYTES ASSET_DIR [ASSET_DIR ...]`
and `capacity-bytes STORE MIN_FREE_BYTES ASSET_BYTES [ASSET_BYTES ...]` are
read-only checks that do not create or lock the store and do not reserve space.
The authoritative capacity check runs inside `import-build` under the store lock.

## Read-only cleanup plan

`import-build` also publishes an immutable `shifty-source-inventory-v1` digest
record in `.sources/<sha>.inventory` (`0444`) before linking the manifest. If
manifest publication fails, rollback removes only a source record created by
that attempt and never deletes a pre-existing one. Verified idempotent retries
do not backfill missing `.sources/` records.

`bash scripts/release-assets.sh cleanup-plan STORE CURRENT_ID PREVIOUS_ID AGE_SECONDS KEEP_MIN [PROTECTED_ID ...]`
is strictly read-only: it never creates, locks, or writes to the store. It
requires an explicit active release ID (`CURRENT_ID`), policy minimums of at
least 14 days (`1209600` seconds) and 3 retained releases, and existing verified
manifests for active, non-empty previous, and explicitly protected releases
(`PROTECTED_ID` arguments and multiline `DEPLOY_ASSET_PROTECTED_RELEASES`). It
checks `find -P` enumeration exit codes explicitly and fails closed on
incomplete listings, symlinks, invalid or legacy v1 manifests, and pre-`.sources/`
stores without performing any implicit migration.

## Locked cleanup apply

`bash scripts/release-assets.sh cleanup-apply STORE CURRENT_ID PREVIOUS_ID AGE_SECONDS KEEP_MIN [PROTECTED_ID ...]`
acquires the same `flock` used by `import-build`, recalculates the full
validated plan from scratch, and deletes only eligible manifests, unreferenced
assets, empty subdirectories under `assets/`, and validated direct-child stale
entries in `.staging/` (NUL-delimited). It never removes `.sources/` records,
so interrupted cleanups remain retryable and same-SHA conflict protection holds
throughout.
