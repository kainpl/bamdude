"""MakerWorld integration routes.

User pastes a MakerWorld URL → BamDude resolves it → shows plate list →
one-click import/print. The URL-paste flow covers the actual discovery
pattern (Reddit/YouTube/shared links) without needing to replicate
MakerWorld's whole search UI.

Search/browse endpoints are intentionally NOT exposed: the public-facing
``design/search`` endpoint returns empty results from server-originated
requests.

The routes reach the site only through the model-provider seam
(``services/model_providers``, upstream #2845): the registry picks the
provider for a pasted URL or a named ``source_type``, the descriptor owns the
URL shape, the folder name and the permissions, and a per-request
``ProviderService`` does the network work. The endpoints, their shapes and
the import history / meta / covers stay MakerWorld's — a second site gets
its own storage and UI when it arrives.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.routes.cloud import resolve_api_key_cloud_owner
from backend.app.api.routes.library import _LIBRARY_MEDIA_READ, _ensure_library_file_visible
from backend.app.core.auth import RequirePermission, require_media_permission, require_permission, security
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.models.library import LibraryFile
from backend.app.models.library_file_makerworld_meta import LibraryFileMakerworldMeta
from backend.app.models.user import User
from backend.app.schemas.library_file_makerworld_meta import LibraryFileMakerworldMetaResponse
from backend.app.schemas.makerworld import (
    MakerWorldAlreadyImportedEntry,
    MakerWorldImportRequest,
    MakerWorldImportResponse,
    MakerWorldImportsPage,
    MakerWorldImportsPaginationMeta,
    MakerWorldLibraryStatusRequest,
    MakerWorldRecentImport,
    MakerWorldResolvedModel,
    MakerWorldResolveRequest,
    MakerWorldStatus,
)
from backend.app.services.library_ingest import read_access
from backend.app.services.model_providers import makerworld_provider, registry
from backend.app.services.model_providers.base import (
    ModelProvider,
    ProviderAuthError,
    ProviderError,
    ProviderForbiddenError,
    ProviderNotFoundError,
    ProviderResourceRef,
    ProviderService,
    ProviderUnavailableError,
    ProviderUrlError,
)
from backend.app.services.model_providers.makerworld.meta import build_meta_dict, download_covers
from backend.app.services.model_providers.makerworld.service import MakerWorldService
from backend.app.services.product_sync import resync_file_products

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/makerworld", tags=["makerworld"])

_SOURCE_TYPE = makerworld_provider.source_type


def _provider_for_url(url: str) -> ModelProvider:
    """The registered provider that claims *url* — a pasted link for a host
    nobody serves is a client-input problem, a 400."""
    provider = registry.find_for_url(url)
    if provider is None or getattr(provider, "configured_origin", False):
        raise HTTPException(status_code=400, detail=f"This link is not from a supported model site: {url!r}")
    return provider


def _provider_for_source(source_type: str) -> ModelProvider:
    """The registered provider with this ``source_type``.

    Import names a resource by id, not by URL, so the source type is all
    there is to route on. The detail is built here: ``str(KeyError)`` is the
    repr of its argument and would ship the quotes to the client.
    """
    try:
        provider = registry.get(source_type)
    except KeyError:
        provider = None
    # A provider with an administrator-configured origin (Manyfold) has its own routes, with its
    # own publication check and file naming; it is never reached through these, whatever the ids
    # look like — and before any call to it or the creation of its folder.
    if provider is None or getattr(provider, "configured_origin", False):
        raise HTTPException(status_code=400, detail=f"No model provider registered for source_type {source_type!r}")
    return provider


async def _authorize_for_provider(
    provider: ModelProvider,
    permission: Permission | None,
    route_permission: Permission,
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
    x_api_key: str | None,
) -> None:
    """Apply *provider*'s own permission on top of the route's.

    The route already checked ``route_permission`` (MakerWorld's — every
    endpoint names its permission). Which provider a request uses is known
    only once the body is read (``source_type`` on import, the pasted URL on
    resolve), so a provider whose permission differs is checked here: a
    second model site is never imported under MakerWorld's permission
    (upstream #2845). A provider that declares none is refused rather than
    read as unrestricted.
    """
    if permission is None:
        raise HTTPException(
            status_code=500,
            detail=f"Model provider {provider.source_type!r} declares no permission for this operation",
        )
    if permission == route_permission:
        return
    await require_permission(permission)(request=request, credentials=credentials, x_api_key=x_api_key)


async def _build_service(
    db: AsyncSession,
    provider: ModelProvider,
    current_user: User | None,
    api_key_cloud_owner: User | None = None,
) -> ProviderService:
    """One per-request service, built by *provider*.

    Identity (JWT user, else the API key's owner, else the ownerless global
    token) and credential seeding live in ``provider.build_service`` — the
    routes never re-implement them.
    """
    return await provider.build_service(db=db, user=current_user, api_key_owner=api_key_cloud_owner)


def _map_service_error(exc: ProviderError) -> HTTPException:
    """Translate provider service exceptions into HTTP responses."""
    if isinstance(exc, ProviderUrlError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, ProviderAuthError):
        return HTTPException(status_code=401, detail=str(exc))
    if isinstance(exc, ProviderForbiddenError):
        # 403 forwards the site's own refusal message (content-gated,
        # region-locked, requires points, etc.) — UI surfaces it verbatim.
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, ProviderNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ProviderUnavailableError):
        return HTTPException(status_code=502, detail=str(exc))
    return HTTPException(status_code=500, detail=f"Model provider error: {exc}")


async def _fetch_makerworld_meta(
    service: MakerWorldService,
    *,
    library_file_id: int,
    model_id: int,
    profile_id: int | None,
    variant_url: str,
) -> dict[str, Any]:
    """Everything a ``LibraryFileMakerworldMeta`` row holds for one plate —
    the design (already fetched by ``get_download``; memoised in the
    service), the instance list, and the two covers written to disk."""
    design = await service.get_design(model_id)
    envelope = await service.get_design_instances(model_id)
    instances = envelope.get("hits") if isinstance(envelope.get("hits"), list) else []
    variant_cover_url: str | None = None
    for inst in instances or []:
        if isinstance(inst, dict) and inst.get("profileId") == profile_id:
            cov = inst.get("cover")
            if isinstance(cov, str):
                variant_cover_url = cov
            break
    alphanumeric_model_id = design.get("modelId") if isinstance(design.get("modelId"), str) else None
    meta_dict = build_meta_dict(
        library_file_id=library_file_id,
        design=design,
        instances=instances or [],
        profile_id=profile_id,
        variant_url=variant_url,
        model_id_alphanumeric=alphanumeric_model_id,
    )
    cover_url = design.get("coverUrl") if isinstance(design.get("coverUrl"), str) else None
    cover_rel, variant_cover_rel = await download_covers(
        service,
        library_file_id=library_file_id,
        cover_url=cover_url,
        variant_cover_url=variant_cover_url,
    )
    return {**meta_dict, "cover_path": cover_rel, "variant_cover_path": variant_cover_rel}


@router.get("/thumbnail")
async def proxy_thumbnail(
    url: str = Query(..., description="MakerWorld CDN image URL (makerworld.bblmw.com or public-cdn.bblmw.com)"),
    _=Depends(require_media_permission(makerworld_provider.view_permission)),
):
    """Proxy a MakerWorld CDN thumbnail.

    The SPA's ``img-src`` CSP only allows ``'self' data: blob:`` — hotlinking
    from makerworld.bblmw.com is blocked. This endpoint refetches the image
    server-side and returns it with a long cache window.

    A media token in ``?token=`` (or the ordinary headers) under the
    provider's view permission (audit D9 a2): ``<img>`` tags can't send
    Authorization headers. It was anonymous — the pictures are MakerWorld's
    public CDN — but an anonymous route made the server fetch on behalf of
    anyone who could reach it; the page that uses it is a signed-in page. The
    SSRF guard inside ``fetch_thumbnail`` still restricts the upstream host to
    the provider's declared CDN allowlist. Whitelisted in ``auth_middleware``
    so the request reaches this gate at all.

    URLs are content-addressable (filename contains a hash), so the
    aggressive ``immutable`` cache-control is safe.
    """
    service = MakerWorldService(thumbnail_hosts=makerworld_provider.thumbnail_hosts())
    try:
        payload, content_type = await service.fetch_thumbnail(url)
    except ProviderError as exc:
        raise _map_service_error(exc) from exc
    finally:
        await service.close()

    return Response(
        content=payload,
        media_type=content_type,
        headers={
            "Cache-Control": "public, max-age=86400, immutable",
        },
    )


@router.get("/status", response_model=MakerWorldStatus)
async def get_status(
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(makerworld_provider.view_permission),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """Report whether the caller can import 3MFs (needs a Bambu Cloud token).

    API-keyed callers (which return None from ``current_user``) get the owner
    User via ``resolve_api_key_cloud_owner`` when the key carries the
    cloud-access scope, so ``has_cloud_token`` reflects the owning user's
    stored token rather than always reporting ``False`` (#1777).

    ``sign_in_expired`` is the provider's ``credential_rejected``: a stored
    token Bambu has refused. It is its own state — "sign in" said to someone
    who believes they already are was the confusion #2562 fixed.
    """
    service = await _build_service(db, makerworld_provider, current_user, api_key_cloud_owner)
    try:
        status = await service.get_status(db)
    finally:
        await service.close()
    return MakerWorldStatus(
        has_cloud_token=status.authenticated,
        can_download=status.can_download,
        sign_in_expired=status.credential_rejected,
    )


@router.post("/resolve", response_model=MakerWorldResolvedModel)
async def resolve_url(
    body: MakerWorldResolveRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(makerworld_provider.view_permission),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    """Resolve a MakerWorld URL to full model metadata + plate list.

    The response also tells the caller which (if any) LibraryFile rows already
    exist for the same model URL, so the UI can show an "Already imported"
    badge and skip a redundant download.
    """
    provider = _provider_for_url(body.url)
    await _authorize_for_provider(
        provider, provider.view_permission, makerworld_provider.view_permission, request, credentials, x_api_key
    )
    try:
        ref = provider.parse_url(body.url)
    except ProviderError as exc:
        raise _map_service_error(exc) from exc
    model_id = int(ref.external_id)
    profile_id = int(ref.sub_id) if ref.sub_id else None

    service = await _build_service(db, provider, current_user, api_key_cloud_owner)
    try:
        # The provider merges MakerWorld's per-instance printer compatibility
        # into the instance list (A.44) — the route passes it through.
        resolved = await service.resolve(ref)
    except ProviderError as exc:
        raise _map_service_error(exc) from exc
    finally:
        await service.close()

    # Every library row that belongs to this model — the provider's
    # ``source_url_filter`` owns what "belongs" means (the whole-model key
    # plus every ``#profileId-{n}`` plate key for MakerWorld).
    from backend.app.api.routes.library import library_file_name_visible
    from backend.app.api.routes.library_thumbnail_jobs import request_authority

    access = await read_access(db, authority=await request_authority(request, current_user))
    existing_q = await db.execute(
        select(
            LibraryFile.id,
            LibraryFile.source_url,
            LibraryFile.folder_id,
            LibraryFile.filename,
        ).where(
            provider.source_url_filter(LibraryFile.source_url, str(model_id)),
            LibraryFile.deleted_at.is_(None),
            library_file_name_visible(access.scope, access.user_id),
        )
    )
    already_imported_rows = list(existing_q.all())
    already_imported = [row[0] for row in already_imported_rows]

    # Per-plate dedupe map for the instance picker, keyed by the plate's
    # profile id as a string (JSON has no int keys). Each row's key comes back
    # through the provider's own URL parser.
    model_key = provider.canonical_url(ProviderResourceRef(source_type=provider.source_type, external_id=str(model_id)))
    already_imported_by_profile: dict[str, MakerWorldAlreadyImportedEntry] = {}
    for lib_id, src, folder_id_val, filename_val in already_imported_rows:
        entry = MakerWorldAlreadyImportedEntry(
            library_file_id=lib_id,
            folder_id=folder_id_val,
            filename=filename_val,
        )
        if src == model_key:
            # Legacy whole-model import — keep under the conventional "0"
            # bucket so the frontend can surface a "this model was imported
            # before any plate was promoted" badge.
            already_imported_by_profile.setdefault("0", entry)
            continue
        try:
            row_ref = provider.parse_url(src or "")
        except ProviderError:
            continue
        if row_ref.sub_id:
            already_imported_by_profile.setdefault(row_ref.sub_id, entry)

    return MakerWorldResolvedModel(
        model_id=model_id,
        profile_id=profile_id,
        design=resolved.design,
        instances=resolved.instances,
        already_imported_library_ids=already_imported,
        already_imported_by_profile_id=already_imported_by_profile,
    )


@router.post("/library-status", response_model=dict[str, list[int]])
async def library_status(
    body: MakerWorldLibraryStatusRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(makerworld_provider.view_permission),
):
    """Which of these models the library already holds: model id → the ids of its files the caller may read.

    Every asked id is in the answer, with an empty list when nothing matches. Read from the database alone,
    by ``resolve``'s own rule of what belongs to a model: a page of a collection asks about hundreds at once,
    and MakerWorld answers that many requests with 429 (upstream #3527).
    """
    from backend.app.api.routes.library import library_file_name_visible
    from backend.app.api.routes.library_thumbnail_jobs import request_authority

    held: dict[str, list[int]] = {str(model_id): [] for model_id in body.model_ids}
    if not held:
        return held
    access = await read_access(db, authority=await request_authority(request, current_user))
    rows = await db.execute(
        select(LibraryFile.id, LibraryFile.source_url)
        .where(
            or_(*(makerworld_provider.source_url_filter(LibraryFile.source_url, model_id) for model_id in held)),
            library_file_name_visible(access.scope, access.user_id),
        )
        .order_by(LibraryFile.id)
    )
    for file_id, source_url in rows:
        held[makerworld_provider.parse_url(source_url).external_id].append(file_id)
    return held


@router.post("/import", response_model=MakerWorldImportResponse)
async def import_instance(
    body: MakerWorldImportRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(makerworld_provider.import_permission),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
):
    """Download a specific MakerWorld instance (plate configuration) and save
    the 3MF into the library.

    De-duplicates by canonicalised source URL — if the same MakerWorld plate
    was imported before, that existing LibraryFile is returned and no new
    download happens.
    """
    from backend.app.api.routes.library_thumbnail_jobs import request_authority

    # The provider first: an unknown ``source_type`` is a 400 before the
    # default folder gets auto-created as a side effect, and the permission
    # that applies on top of the route's is the resolved provider's.
    provider = _provider_for_source(body.source_type)
    await _authorize_for_provider(
        provider, provider.import_permission, makerworld_provider.import_permission, request, credentials, x_api_key
    )

    from backend.app.services import model_import

    ingest_authority = await request_authority(request, current_user)
    # Folder resolution, de-duplication, download and the library's ingest door
    # are the provider-neutral core (``services/model_import``); what is
    # MakerWorld's stays here: the file's name, the cloud credential that guards
    # the publication, and the meta row below.
    from backend.app.services.library_folder_access import request_actor

    effective_folder = await model_import.destination_folder(
        db, provider, body.folder_id, ingest_authority, actor=await request_actor(request, db, current_user)
    )

    # API-keyed callers carry identity on the key, not in current_user — see
    # the /status handler comment and #1777. The same resolved user is reused
    # for created_by_id on save_3mf_bytes_to_library below so the library row
    # is attributed to the key's owner rather than NULL.
    cloud_token_user = current_user or api_key_cloud_owner
    service = await _build_service(db, provider, current_user, api_key_cloud_owner)
    # One close for the whole request: the meta row and the covers below reuse
    # this service after the 3MF is saved.
    try:
        ref = ProviderResourceRef(
            source_type=provider.source_type,
            external_id=str(body.model_id),
            sub_id=str(body.profile_id) if body.profile_id else None,
        )

        def filename_for(info) -> str:
            # Basename-strip any path components from the upstream filename so a
            # malicious response (``name: "../../evil.3mf"``) can't persist a
            # suspect string into the library row or the UI. On-disk storage uses
            # a UUID filename regardless (see library.py), so this is
            # defence-in-depth. MakerWorld emits percent-encoded names (`%20` for
            # spaces, etc.) because the same string round-trips through HTTP URLs
            # in the CDN download path — decode before persisting so every UI
            # surface shows the human-readable form.
            raw_name = info.suggested_filename
            if isinstance(raw_name, str) and raw_name.strip():
                suggested_name = os.path.basename(unquote(raw_name.strip())) or f"makerworld-{body.model_id}.3mf"
            else:
                suggested_name = f"makerworld-{body.model_id}.3mf"
            # The server-provided human-readable name is the file's name; the
            # signed URL's path ends in a UUID that means nothing to a user and is
            # never used. ``download`` has proven the bytes are a 3MF container,
            # and the library decides a file's type by its name: a name without
            # the ending (``Benchy``) gets it, in whatever case it came
            # (``Model.3MF`` is kept as it is).
            if not suggested_name.lower().endswith(".3mf"):
                suggested_name = f"{suggested_name}.3mf"
            return suggested_name

        # ``credential_snapshot`` is MakerWorld's (the caller's Bambu Cloud
        # sign-in); a provider without one guards nothing here.
        snapshot = getattr(service, "credential_snapshot", None)

        async def fresh_authority():
            return await request_authority(request, current_user)

        try:
            imported = await model_import.import_resource(
                db,
                provider=provider,
                service=service,
                ref=ref,
                folder=effective_folder,
                authority=ingest_authority,
                fresh_authority=fresh_authority,
                created_by_id=cloud_token_user.id if cloud_token_user else None,
                filename_for=filename_for,
                credential_snapshots=(snapshot,) if snapshot is not None else (),
            )
        except ProviderError as exc:
            raise _map_service_error(exc) from exc
        profile_id = int(imported.ref.sub_id) if imported.ref.sub_id else None
        source_url = imported.source_url
        if imported.result is None:
            # The same plate was imported before: that row, and no download.
            return MakerWorldImportResponse(
                library_file_id=imported.file.id,
                filename=imported.file.filename,
                folder_id=imported.file.folder_id,
                profile_id=profile_id,
                was_existing=True,
            )
        library_file = imported.file
        was_existing = imported.was_existing

        # MakerWorld's meta row + locally stored covers (m056 — MakerWorld's
        # own table). A meta failure never breaks the import: the 3MF is
        # already on disk and the LibraryFile row is committed.
        if not was_existing and provider is makerworld_provider:
            try:
                meta = await _fetch_makerworld_meta(
                    service,
                    library_file_id=library_file.id,
                    model_id=body.model_id,
                    profile_id=profile_id,
                    variant_url=source_url,
                )
                from backend.app.services.cloud_credentials import guard_snapshot
                from backend.app.services.domain_authority import guard

                await guard(db, ingest_authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
                if snapshot is not None:
                    await guard_snapshot(db, snapshot)
                current_file = await db.scalar(LibraryFile.active().where(LibraryFile.id == library_file.id))
                if current_file is None or current_file.file_hash != library_file.file_hash:
                    raise HTTPException(409, {"code": "source_changed"})
                db.add(LibraryFileMakerworldMeta(**meta))
                await db.commit()
            except Exception as exc:
                logger.warning("MakerWorld meta save failed for library_file_id=%s: %s", library_file.id, exc)
                await db.rollback()
    finally:
        await service.close()

    return MakerWorldImportResponse(
        library_file_id=library_file.id,
        filename=library_file.filename,
        folder_id=library_file.folder_id,
        profile_id=profile_id,
        was_existing=was_existing,
    )


def _row_to_recent_import(row: LibraryFile, meta: LibraryFileMakerworldMeta | None) -> MakerWorldRecentImport:
    """Project a (library_file, meta?) pair into the wire shape."""
    return MakerWorldRecentImport(
        library_file_id=row.id,
        filename=row.filename,
        folder_id=row.folder_id,
        thumbnail_path=row.thumbnail_path,
        source_url=row.source_url,
        created_at=row.created_at.isoformat() if row.created_at else "",
        title=meta.title if meta else None,
        author_name=meta.author_name if meta else None,
        sliced_for=meta.sliced_for if meta else None,
        profile_id=meta.profile_id if meta else None,
        has_cover=bool(meta and meta.cover_path),
        has_variant_cover=bool(meta and meta.variant_cover_path),
    )


@router.post(
    "/imports/{library_file_id}/redownload",
    response_model=MakerWorldImportResponse,
)
async def redownload_import(
    library_file_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(makerworld_provider.import_permission),
    api_key_cloud_owner: User | None = Depends(resolve_api_key_cloud_owner),
):
    """Re-download a previously imported MakerWorld variant — overwrites
    on-disk bytes, refreshes the meta row, re-downloads covers.

    Keeps the same ``library_file_id`` (and FK references — queue items,
    project links, archives) intact: only the file bytes + metadata are
    refreshed. The dedupe-skip on ``/import`` deliberately means clicking
    Import again is a no-op; users who actually want fresh bytes (the
    creator pushed an update on MakerWorld) come through this endpoint.
    """
    import uuid

    from backend.app.api.routes import library as library_routes
    from backend.app.api.routes.library_thumbnail_jobs import request_authority
    from backend.app.services import swap_compatibility
    from backend.app.services.cloud_credentials import guard_snapshot
    from backend.app.services.domain_authority import guard
    from backend.app.services.library_file_runtime import upload_writes
    from backend.app.services.library_helpers import sync_system_tags
    from backend.app.services.library_ingest import find_reusable_row, prepare_reuse, read_access

    authority = await request_authority(request, current_user)
    lib = await db.scalar(LibraryFile.active().where(LibraryFile.id == library_file_id))
    if lib is None:
        raise HTTPException(404, "Library file not found")
    (await read_access(db, authority=authority)).ensure(lib)
    if lib.source_type != _SOURCE_TYPE or not lib.source_url:
        raise HTTPException(400, "This library file is not a MakerWorld import")
    from backend.app.services.library_identity import LibraryIdentity

    # The row the caller chose (A32) and the MakerWorld address the re-download is about.
    identity = LibraryIdentity.capture(lib)
    old_file_path = lib.file_path
    source_url = lib.source_url
    old_external = lib.is_external
    filename = lib.filename
    try:
        ref = makerworld_provider.parse_url(lib.source_url)
    except ProviderError as exc:
        raise HTTPException(400, "MakerWorld source is unavailable") from exc
    model_id = int(ref.external_id)
    service = await _build_service(db, makerworld_provider, current_user, api_key_cloud_owner)
    if not old_external:
        return await _redownload_as_version(
            db,
            service,
            ref=ref,
            identity=identity,
            library_file_id=library_file_id,
            model_id=model_id,
            source_url=source_url,
            authority=authority,
            actor=current_user,
        )
    stage = library_routes.get_library_files_dir() / f"{uuid.uuid4().hex}.3mf"
    committed = False
    commit_attempted = False
    thumbnail = None
    try:
        try:
            info = await service.get_download(ref)
            download = await service.download(info)
        except ProviderError as exc:
            raise _map_service_error(exc) from exc
        profile_id = int(info.ref.sub_id) if info.ref.sub_id else None
        await upload_writes.run(library_routes._write_upload, stage, download.file_bytes)
        prepared = await library_routes._prepare_library_source(stage, filename)
        thumbnail = await library_routes._publish_prepared_thumbnail(prepared)
        presence = await prepare_reuse(
            db, content_hash=prepared.digest, access=await read_access(db, authority=authority)
        )
        # Remote metadata/cover work also precedes the short account/source writer.
        meta = None
        try:
            meta = await _fetch_makerworld_meta(
                service,
                library_file_id=library_file_id,
                model_id=model_id,
                profile_id=profile_id,
                variant_url=source_url,
            )
        except Exception:
            logger.warning("MakerWorld metadata was unavailable during refresh")
        await guard(db, authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
        if service.credential_snapshot is not None:
            await guard_snapshot(db, service.credential_snapshot)
        lib = await db.scalar(
            LibraryFile.active()
            .where(LibraryFile.id == library_file_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if not identity.matches(lib) or lib.source_url != source_url:
            raise HTTPException(409, {"code": "source_changed"})
        access = await read_access(db, authority=authority)
        access.ensure(lib)
        await find_reusable_row(db, content_hash=prepared.digest, access=access, presence=presence)
        # Publish an owned prepared file by pointer; never overwrite shared old bytes before authorization.
        lib.file_path = library_routes.to_relative_path(stage)
        lib.is_external = False
        lib.file_size = len(download.file_bytes)
        lib.file_hash = prepared.digest
        lib.file_metadata = library_routes._without_print_name(prepared.metadata)
        lib.thumbnail_path = thumbnail
        swap_compatibility.declare_ingest(lib, swap_compatibility.classify_external_name(filename), origin="classifier")
        await db.flush()
        await sync_system_tags(db, lib)
        await resync_file_products(db, lib.id)
        if meta is not None:
            existing_meta = await db.scalar(
                select(LibraryFileMakerworldMeta).where(LibraryFileMakerworldMeta.library_file_id == lib.id)
            )
            if existing_meta is None:
                db.add(LibraryFileMakerworldMeta(**meta))
            else:
                for key, value in meta.items():
                    if key != "library_file_id":
                        setattr(existing_meta, key, value)
        commit_attempted = True
        await db.commit()
        committed = True
    finally:
        await service.close()
        if not committed:
            await db.rollback()
            if not commit_attempted:
                await library_routes._discard_ingest_stage(stage, thumbnail)
            # An uncertain commit may already reference our bytes. Retain them for reconciliation.

    if not old_external:
        old_path = library_routes.to_absolute_path(old_file_path)
        if old_path is not None and old_path.resolve().is_relative_to(library_routes.get_library_files_dir().resolve()):
            from backend.app.models.archive import PrintArchive

            referenced = await db.scalar(select(LibraryFile.id).where(LibraryFile.file_path == old_file_path).limit(1))
            archived = await db.scalar(
                select(PrintArchive.id)
                .where((PrintArchive.file_path == old_file_path) | (PrintArchive.source_3mf_path == old_file_path))
                .limit(1)
            )
            await db.commit()
            if referenced is None and archived is None:
                await library_routes._discard_ingest_stage(old_path)

    return MakerWorldImportResponse(
        library_file_id=lib.id,
        filename=lib.filename,
        folder_id=lib.folder_id,
        profile_id=profile_id,
        was_existing=True,
    )


async def _redownload_as_version(
    db: AsyncSession,
    service,
    *,
    ref,
    identity,
    library_file_id: int,
    model_id: int,
    source_url: str,
    authority,
    actor,
) -> MakerWorldImportResponse:
    """A managed import's fresh bytes go through the version door (spec library-file-new-version r3, §1): the
    row keeps its id and links, its old bytes become its previous version, its products follow the pairing."""
    from backend.app.api.routes import library as library_routes
    from backend.app.services import model_import
    from backend.app.services.cloud_credentials import guard_snapshot
    from backend.app.services.domain_authority import guard
    from backend.app.services.library_file_runtime import upload_writes
    from backend.app.services.library_ingest import read_access
    from backend.app.services.library_versions import VersionRefused, refusal_http, write_version

    stage = model_import.new_staging_file()
    try:
        try:
            info = await service.get_download(ref)
            download = await service.download(info)
        except ProviderError as exc:
            raise _map_service_error(exc) from exc
        profile_id = int(info.ref.sub_id) if info.ref.sub_id else None
        await upload_writes.run(library_routes._write_upload, stage, download.file_bytes)
        meta = None
        try:
            meta = await _fetch_makerworld_meta(
                service,
                library_file_id=library_file_id,
                model_id=model_id,
                profile_id=profile_id,
                variant_url=source_url,
            )
        except Exception:
            logger.warning("MakerWorld metadata was unavailable during refresh")

        async def publish_source(session: AsyncSession, lib: LibraryFile) -> None:
            await guard(session, authority, permissions=(Permission.LIBRARY_UPLOAD.value,))
            if service.credential_snapshot is not None:
                await guard_snapshot(session, service.credential_snapshot)
            if lib.source_url != source_url:
                raise VersionRefused("source_changed")
            if meta is None:
                return
            existing = await session.scalar(
                select(LibraryFileMakerworldMeta).where(LibraryFileMakerworldMeta.library_file_id == lib.id)
            )
            if existing is None:
                session.add(LibraryFileMakerworldMeta(**meta))
            else:
                for key, value in meta.items():
                    if key != "library_file_id":
                        setattr(existing, key, value)

        try:
            outcome = await write_version(
                db,
                identity=identity,
                staged=stage,
                access=await read_access(db, authority=authority),
                actor=actor,
                origin="makerworld",
                before_commit=publish_source,
            )
            if outcome.kind == "same_bytes":
                # The same bytes: no version, but the source's description and covers are still refreshed.
                lib = await db.get(LibraryFile, library_file_id, populate_existing=True)
                await publish_source(db, lib)
                await db.commit()
        except VersionRefused as refused:
            await db.rollback()
            raise refusal_http(refused) from refused
    finally:
        await service.close()
        await asyncio.to_thread(stage.unlink, True)

    lib = outcome.file
    return MakerWorldImportResponse(
        library_file_id=lib.id,
        filename=lib.filename,
        folder_id=lib.folder_id,
        profile_id=profile_id,
        was_existing=True,
    )


@router.get("/recent-imports", response_model=list[MakerWorldRecentImport])
async def recent_imports(
    request: Request,
    limit: int = 10,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(makerworld_provider.view_permission),
):
    """Last N MakerWorld imports, newest first.

    Compact summary for "recent" widgets; the History tab uses the
    paginated :func:`list_imports` endpoint below instead. ``limit`` is
    clamped to ``[1, 50]`` to keep payloads sensible.
    """
    from backend.app.api.routes.library import library_file_name_visible
    from backend.app.api.routes.library_thumbnail_jobs import request_authority

    access = await read_access(db, authority=await request_authority(request, current_user))
    capped = max(1, min(50, int(limit)))
    result = await db.execute(
        LibraryFile.active()
        .where(LibraryFile.source_type == _SOURCE_TYPE)
        .where(library_file_name_visible(access.scope, access.user_id))
        .order_by(LibraryFile.created_at.desc())
        .limit(capped)
    )
    rows = list(result.scalars().all())
    if not rows:
        return []
    meta_by_id: dict[int, LibraryFileMakerworldMeta] = {}
    meta_rows = await db.execute(
        select(LibraryFileMakerworldMeta).where(LibraryFileMakerworldMeta.library_file_id.in_([r.id for r in rows]))
    )
    for meta in meta_rows.scalars().all():
        meta_by_id[meta.library_file_id] = meta
    return [_row_to_recent_import(row, meta_by_id.get(row.id)) for row in rows]


@router.get("/imports", response_model=MakerWorldImportsPage)
async def list_imports(
    request: Request,
    page: int = Query(1, ge=1),
    per_page: int = Query(24, ge=1, le=200),
    search: str | None = Query(None, description="Match against filename / meta title / author"),
    sort_by: str = Query("date-desc", description="One of date-desc / date-asc / name-asc / name-desc"),
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(makerworld_provider.view_permission),
):
    """Paginated, searchable, sortable MakerWorld import history.

    Drives the "Історія" tab grid on the MakerWorld page. Joins
    ``library_files`` with ``library_file_makerworld_meta`` so search can
    match meta fields (title, author) on top of the raw filename. Sort
    options mirror the Archives page.
    """
    from sqlalchemy import or_

    base_filters = [
        LibraryFile.source_type == _SOURCE_TYPE,
        LibraryFile.deleted_at.is_(None),
    ]
    from backend.app.api.routes.library import library_file_name_visible
    from backend.app.api.routes.library_thumbnail_jobs import request_authority

    access = await read_access(db, authority=await request_authority(request, current_user))
    base_filters.append(library_file_name_visible(access.scope, access.user_id))

    if search:
        like = f"%{search.strip()}%"
        base_filters.append(
            or_(
                LibraryFile.filename.ilike(like),
                LibraryFileMakerworldMeta.title.ilike(like),
                LibraryFileMakerworldMeta.author_name.ilike(like),
            )
        )

    # We always LEFT JOIN meta so a search on meta fields can hit it; rows
    # without meta still surface (their meta columns are NULL → won't
    # match the OR-clause, which is correct).
    query_base = (
        select(LibraryFile)
        .outerjoin(
            LibraryFileMakerworldMeta,
            LibraryFileMakerworldMeta.library_file_id == LibraryFile.id,
        )
        .where(*base_filters)
    )

    # Total count for pagination meta — same WHERE/JOIN, no ORDER/LIMIT.
    from sqlalchemy import func as _func

    count_q = (
        select(_func.count())
        .select_from(
            LibraryFile.__table__.outerjoin(
                LibraryFileMakerworldMeta.__table__,
                LibraryFileMakerworldMeta.library_file_id == LibraryFile.id,
            )
        )
        .where(*base_filters)
    )
    total = (await db.execute(count_q)).scalar() or 0

    sort_map = {
        "date-desc": LibraryFile.created_at.desc(),
        "date-asc": LibraryFile.created_at.asc(),
        "name-asc": LibraryFile.filename.asc(),
        "name-desc": LibraryFile.filename.desc(),
    }
    order_clause = sort_map.get(sort_by, sort_map["date-desc"])

    offset = (page - 1) * per_page
    rows_q = query_base.order_by(order_clause).limit(per_page).offset(offset)
    rows = list((await db.execute(rows_q)).scalars().all())

    meta_by_id: dict[int, LibraryFileMakerworldMeta] = {}
    if rows:
        meta_rows = await db.execute(
            select(LibraryFileMakerworldMeta).where(LibraryFileMakerworldMeta.library_file_id.in_([r.id for r in rows]))
        )
        for meta in meta_rows.scalars().all():
            meta_by_id[meta.library_file_id] = meta

    import math as _math

    last_page = max(1, _math.ceil(total / per_page)) if total else 1

    return MakerWorldImportsPage(
        data=[_row_to_recent_import(row, meta_by_id.get(row.id)) for row in rows],
        meta=MakerWorldImportsPaginationMeta(
            total=total,
            current_page=page,
            per_page=per_page,
            last_page=last_page,
        ),
    )


@router.get(
    "/imports/{library_file_id}/meta",
    response_model=LibraryFileMakerworldMetaResponse,
)
async def get_makerworld_meta(
    library_file_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User | None = RequirePermission(makerworld_provider.view_permission),
):
    """Get the MakerWorld metadata row for a library file.

    The file is resolved through the library's own visibility rule first, as
    both import lists do: another user's import under ``library:read_own`` and
    an import in the trash are the same 404 as a row that has no metadata.
    """
    from backend.app.api.routes.library import library_file_name_visible
    from backend.app.api.routes.library_thumbnail_jobs import request_authority

    access = await read_access(db, authority=await request_authority(request, current_user))
    visible = (
        await db.execute(
            LibraryFile.active()
            .with_only_columns(LibraryFile.id)
            .where(LibraryFile.id == library_file_id)
            .where(library_file_name_visible(access.scope, access.user_id))
        )
    ).scalar_one_or_none()
    if visible is None:
        raise HTTPException(status_code=404, detail="No MakerWorld metadata for this library file")
    meta = (
        await db.execute(
            select(LibraryFileMakerworldMeta).where(LibraryFileMakerworldMeta.library_file_id == library_file_id)
        )
    ).scalar_one_or_none()
    if meta is None:
        raise HTTPException(status_code=404, detail="No MakerWorld metadata for this library file")
    return LibraryFileMakerworldMetaResponse(
        library_file_id=meta.library_file_id,
        title=meta.title,
        description=meta.description,
        author_name=meta.author_name,
        author_profile_url=meta.author_profile_url,
        license=meta.license,
        original_design_id=meta.original_design_id,
        variant_title=meta.variant_title,
        variant_description=meta.variant_description,
        variant_url=meta.variant_url,
        profile_id=meta.profile_id,
        sliced_for=meta.sliced_for,
        compatible_models=meta.compatible_models,
        needs_ams=meta.needs_ams,
        material_count=meta.material_count,
        materials=meta.materials,
        model_id_alphanumeric=meta.model_id_alphanumeric,
        has_cover=bool(meta.cover_path),
        has_variant_cover=bool(meta.variant_cover_path),
        imported_at=meta.imported_at,
    )


def _serve_local_cover(rel_path: str | None) -> Response:
    """Serve a cover image file from disk with proper Content-Type."""
    if not rel_path:
        raise HTTPException(status_code=404, detail="Cover not available")
    from pathlib import Path as _Path

    from backend.app.core.config import settings as _settings

    abs_path = _Path(_settings.base_dir) / rel_path
    if not abs_path.exists() or not abs_path.is_file():
        raise HTTPException(status_code=404, detail="Cover file missing")
    ext = abs_path.suffix.lower()
    mime = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }.get(ext, "application/octet-stream")
    return Response(content=abs_path.read_bytes(), media_type=mime, headers={"Cache-Control": "private, max-age=86400"})


@router.get("/imports/{library_file_id}/cover")
async def get_makerworld_cover(
    library_file_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _LIBRARY_MEDIA_READ,
):
    """Serve the model-level cover image saved locally during import.

    A media token in ``?token=`` (or the ordinary headers) — ``<img src>``
    browser fetches can't carry an Authorization header — under the library
    file's own ownership rule (audit D9 a2): the cover belongs to a file in
    somebody's library. ``main.py::PUBLIC_API_PATTERNS`` carries one anchored
    entry for this exact route (``^/api/v1/makerworld/imports/\\d+/cover$``)
    so the request reaches the gate.
    """
    user, can_read_all = auth_result
    _ensure_library_file_visible(await db.get(LibraryFile, library_file_id), user, can_read_all)
    meta = (
        await db.execute(
            select(LibraryFileMakerworldMeta.cover_path).where(
                LibraryFileMakerworldMeta.library_file_id == library_file_id
            )
        )
    ).scalar_one_or_none()
    return _serve_local_cover(meta)


@router.get("/imports/{library_file_id}/cover-variant")
async def get_makerworld_variant_cover(
    library_file_id: int,
    db: AsyncSession = Depends(get_db),
    auth_result: tuple[User | None, bool] = _LIBRARY_MEDIA_READ,
):
    """Serve the variant (plate-level) cover image saved locally.

    Anchored in the whitelist under its own entry
    (``^/api/v1/makerworld/imports/\\d+/cover-variant$``) and gated like
    :func:`get_makerworld_cover`. The path's spelling no longer matters to the
    gate: it once had to END in ``cover`` to satisfy a bare ``"/cover"``
    substring, which is exactly the matching that was removed.
    """
    user, can_read_all = auth_result
    _ensure_library_file_visible(await db.get(LibraryFile, library_file_id), user, can_read_all)
    meta = (
        await db.execute(
            select(LibraryFileMakerworldMeta.variant_cover_path).where(
                LibraryFileMakerworldMeta.library_file_id == library_file_id
            )
        )
    ).scalar_one_or_none()
    return _serve_local_cover(meta)
