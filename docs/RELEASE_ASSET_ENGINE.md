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

Future cleanup must preserve the build ID, source SHA, image ID, OCI digest
reference, and the manifest's complete path/size/hash inventory for each
protected build. Cleanup and retention policy are outside this slice.
