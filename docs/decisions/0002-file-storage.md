# 2. Private object storage through django-storages

**Status:** accepted

**Context.** Invoice images must be kept, are sensitive, and web and worker both need them.

**Decision.** `django-storages` with any S3-compatible service in production, MinIO in Docker
Compose, local disk when running without Docker. Objects are private and no presigned URLs are
handed out: images are streamed by Django views that check permissions.

**Consequences.** One place enforces access. Django carries the image traffic, which is fine at this
volume. MinIO no longer publishes on Docker Hub, so Compose pins a frozen community image, for
development only (`MINIO_IMAGE` overrides it).
