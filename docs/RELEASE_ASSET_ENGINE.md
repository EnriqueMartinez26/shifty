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

`bash scripts/release-assets.sh import-build STORE SOURCE_SHA IMAGE_ID OCI_REF ASSET_DIR`
validates the identity and source inventory, then serializes publication with
the store lock. A source SHA may be reused only with the same complete inventory
of paths, sizes, and hashes. Existing public paths are shared only when their
bytes match; a conflicting path is never overwritten. The manifest is published
after the staged assets have been verified. Reimporting the same build verifies
the existing release instead of rewriting it. Import fails closed if the store
contains a legacy manifest without a recorded source SHA: its inventory cannot
be reliably associated with a source revision.

Future cleanup must preserve the build ID, source SHA, image ID, OCI digest
reference, and the manifest's complete path/size/hash inventory for each
protected build. Cleanup and retention policy are outside this slice.
