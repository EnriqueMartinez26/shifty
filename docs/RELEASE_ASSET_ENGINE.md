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

Future cleanup must preserve the build ID, source SHA, image ID, OCI digest
reference, and the manifest's complete path/size/hash inventory for each
protected build. Cleanup and retention policy are outside this slice.
