from whitenoise.storage import CompressedManifestStaticFilesStorage


class StaticFilesStorage(CompressedManifestStaticFilesStorage):
    # Serve the unhashed file instead of failing the whole page when a file is missing from the
    # manifest (e.g. a stale `collectstatic`).
    manifest_strict = False
