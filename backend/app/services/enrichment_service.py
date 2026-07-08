import json
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_embedding import EvidenceEmbedding
from app.models.evidence_unit import EvidenceUnit
from app.models.paper import Paper
from app.schemas.structure import MultimodalEnrichResponse
from app.services.embedding_index_service import EmbeddingIndexService
from app.services.model_gateway import ModelGateway, ModelGatewayError, get_model_gateway


class EnrichmentService:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        model_gateway: ModelGateway | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.model_gateway = model_gateway or get_model_gateway(settings)

    def enrich_paper(self, paper: Paper, reembed: bool = False) -> MultimodalEnrichResponse:
        evidence = self.db.scalars(
            select(EvidenceUnit)
            .where(
                EvidenceUnit.paper_id == paper.paper_id,
                EvidenceUnit.modality.in_(["table", "formula", "figure"]),
            )
            .order_by(EvidenceUnit.evidence_id)
        ).all()
        changed = []
        all_paper_evidence = self.db.scalars(
            select(EvidenceUnit)
            .where(EvidenceUnit.paper_id == paper.paper_id)
            .order_by(EvidenceUnit.evidence_id)
        ).all()
        for item in evidence:
            proxy, enrichment = self._proxy(item, all_paper_evidence, paper)
            if not proxy:
                continue
            metadata = dict(item.evidence_metadata or {})
            metadata["enrichment"] = enrichment
            item.text_proxy = proxy
            item.evidence_metadata = metadata
            changed.append(item.evidence_id)

        if changed:
            self.db.execute(
                delete(EvidenceEmbedding).where(EvidenceEmbedding.evidence_id.in_(changed))
            )
        self.db.commit()

        if reembed:
            EmbeddingIndexService(self.db, self.settings, self.model_gateway).build_for_paper(paper)
        return MultimodalEnrichResponse(
            paper_id=paper.paper_id, enriched_count=len(changed), reembedded=reembed
        )

    def _proxy(
        self, evidence: EvidenceUnit, all_evidence: list[EvidenceUnit], paper: Paper
    ) -> tuple[str | None, dict]:
        if evidence.modality == "table":
            return self._table_proxy(evidence)
        if evidence.modality == "formula":
            return self._formula_proxy(evidence)
        return self._figure_proxy(evidence, all_evidence, paper)

    def _table_proxy(self, evidence: EvidenceUnit) -> tuple[str, dict]:
        text = self._flatten_json(evidence.content)
        return text, {"type": "table", "method": "rules", "table": {"kept_in_content": True}}

    def _formula_proxy(self, evidence: EvidenceUnit) -> tuple[str, dict]:
        system = "Explain a paper equation in one concise Chinese sentence. Return JSON."
        user = json.dumps({"equation": evidence.content}, ensure_ascii=False)
        try:
            data = self.model_gateway.complete_json(system, user)
            explanation = data.get("explanation") or data.get("text") or data.get("summary")
            if isinstance(explanation, str) and explanation.strip():
                return explanation.strip(), {"type": "formula", "method": "llm"}
        except (ModelGatewayError, NotImplementedError, ValueError, TypeError):
            pass
        return f"Equation: {evidence.content}", {"type": "formula", "method": "fallback"}

    def _figure_proxy(
        self, evidence: EvidenceUnit, all_evidence: list[EvidenceUnit], paper: Paper
    ) -> tuple[str, dict]:
        context = self._nearby_text(evidence, all_evidence)
        base = " ".join(part for part in [evidence.text_proxy, context] if part).strip()
        metadata = {"type": "figure", "method": "caption_context"}
        image_path = self._image_path(evidence, paper)
        if image_path:
            try:
                description = self.model_gateway.describe_image(image_path, base)
                if description.strip():
                    return description.strip(), {
                        "type": "figure",
                        "method": "vision",
                        "image_path": image_path,
                    }
            except (ModelGatewayError, NotImplementedError, ValueError, TypeError) as exc:
                metadata["vision_error"] = str(exc)
                metadata["image_path"] = image_path
        return base or evidence.content, metadata

    def _image_path(self, evidence: EvidenceUnit, paper: Paper) -> str | None:
        raw_path = evidence.asset_path or self._image_path_from_content(evidence.content)
        if not raw_path:
            return None
        path = Path(raw_path)
        if path.is_absolute():
            return str(path) if path.exists() else None
        metadata = paper.paper_metadata or {}
        parsed_dir = metadata.get("parsed_dir")
        if parsed_dir:
            candidate = Path(parsed_dir) / path
            if candidate.exists():
                return str(candidate)
        candidate = Path(self.settings.storage_root).resolve() / "parsed" / paper.paper_id / path
        return str(candidate) if candidate.exists() else None

    def _image_path_from_content(self, content: str) -> str | None:
        try:
            data = json.loads(content)
        except (TypeError, ValueError):
            return None
        source = data.get("image_source") if isinstance(data, dict) else None
        path = source.get("path") if isinstance(source, dict) else None
        return path if isinstance(path, str) and path else None

    def _nearby_text(self, evidence: EvidenceUnit, all_evidence: list[EvidenceUnit]) -> str:
        if evidence.page is None:
            return ""
        parts = [
            item.text_proxy
            for item in all_evidence
            if item.modality == "text" and item.page == evidence.page and item.text_proxy
        ]
        return " ".join(parts[:3])[:1200]

    def _flatten_json(self, value: str) -> str:
        try:
            data = json.loads(value)
        except (TypeError, ValueError):
            return value.strip()
        return self._flatten(data).strip() or value.strip()

    def _flatten(self, value) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return " ".join(self._flatten(item) for item in value)
        if isinstance(value, dict):
            return " ".join(self._flatten(item) for item in value.values())
        return str(value)
