from pathlib import Path

from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.resource_asset import ResourceAsset

ALLOWED_MIME_TYPES = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "text/html",
    "text/markdown",
    "text/x-latex",
    "text/plain",
}


class AssetNotFoundError(Exception):
    pass


class AssetForbiddenError(Exception):
    pass


class AssetUnsupportedMimeError(Exception):
    pass


class AssetRegistryService:
    def __init__(self, db: Session, settings: Settings) -> None:
        self.db = db
        self.storage_root = Path(settings.storage_root).resolve()

    def get_asset(self, asset_id: str) -> ResourceAsset:
        resolved = self.resolve_legacy_asset_id(asset_id)
        asset = self.db.get(ResourceAsset, resolved)
        if asset is None:
            raise AssetNotFoundError("Resource asset not found.")
        self.validate_mime(asset.mime_type)
        return asset

    def list_assets_by_evidence(self, evidence_id: str) -> list[ResourceAsset]:
        return list(
            self.db.scalars(
                select(ResourceAsset)
                .where(ResourceAsset.evidence_id == evidence_id)
                .order_by(ResourceAsset.asset_type, ResourceAsset.variant)
            ).all()
        )

    def resolve_legacy_asset_id(self, asset_id: str) -> str:
        direct = self.db.get(ResourceAsset, asset_id)
        if direct is not None:
            return direct.asset_id
        evidence_id = asset_id.removeprefix("virtual_asset_")
        asset = self.db.scalars(
            select(ResourceAsset)
            .where(ResourceAsset.evidence_id == evidence_id)
            .order_by(ResourceAsset.asset_type, ResourceAsset.variant)
            .limit(1)
        ).first()
        if asset is None:
            return asset_id
        return asset.asset_id

    def validate_mime(self, mime_type: str) -> None:
        if mime_type not in ALLOWED_MIME_TYPES:
            raise AssetUnsupportedMimeError(f"Unsupported resource MIME type: {mime_type}")

    def validate_safe_path(self, relative_path: str) -> Path:
        path = Path(relative_path)
        if path.is_absolute():
            raise AssetForbiddenError("Absolute resource paths are not allowed.")
        target = (self.storage_root / path).resolve()
        try:
            target.relative_to(self.storage_root)
        except ValueError as exc:
            raise AssetForbiddenError("Resource path escapes storage root.") from exc
        if not target.exists() or not target.is_file():
            raise AssetNotFoundError("Resource file not found.")
        return target

    def download_asset(self, asset_id: str):
        asset = self.get_asset(asset_id)
        if asset.relative_path:
            path = self.validate_safe_path(asset.relative_path)
            return FileResponse(
                path,
                media_type=asset.mime_type,
                filename=asset.file_name or path.name,
            )
        if asset.content_text is not None:
            media_type = asset.mime_type
            if media_type.startswith("text/"):
                media_type = f"{media_type}; charset=utf-8"
            return Response(
                content=asset.content_text.encode("utf-8"),
                media_type=media_type,
                headers={
                    "Content-Disposition": (
                        f'attachment; filename="{asset.file_name or asset.asset_id}"'
                    )
                },
            )
        raise AssetNotFoundError("Resource asset has no downloadable content.")
