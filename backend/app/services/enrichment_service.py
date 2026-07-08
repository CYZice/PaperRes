import json
import re
from hashlib import sha256
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.evidence_representation import EvidenceRepresentation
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

    def enrich_paper(
        self,
        paper: Paper,
        reembed: bool = False,
        batch_size: int | None = None,
        resume: bool = True,
        reembed_changed: bool = False,
    ) -> MultimodalEnrichResponse:
        all_multimodal = self.db.scalars(
            select(EvidenceUnit)
            .where(
                EvidenceUnit.paper_id == paper.paper_id,
                EvidenceUnit.modality.in_(["table", "formula", "figure"]),
            )
            .order_by(EvidenceUnit.evidence_id)
        ).all()
        all_representations = self._representations_for_evidence(
            [item.evidence_id for item in all_multimodal]
        )
        evidence = [
            item
            for item in all_multimodal
            if self._needs_enrichment(item, all_representations, resume)
        ]
        if batch_size is not None and batch_size > 0:
            evidence = evidence[:batch_size]

        changed_representation_ids = []
        failed_count = 0
        all_paper_evidence = self.db.scalars(
            select(EvidenceUnit)
            .where(EvidenceUnit.paper_id == paper.paper_id)
            .order_by(EvidenceUnit.evidence_id)
        ).all()
        all_paper_representations = self._representations_for_evidence(
            [item.evidence_id for item in all_paper_evidence]
        )
        for item in evidence:
            representation = None
            try:
                text, metadata, repr_type = self._proxy(
                    item, all_paper_evidence, all_paper_representations, paper
                )
                representation = self._new_representation(item, repr_type, text, metadata)
                self.db.add(representation)
                self.db.commit()

                should_embed = reembed or reembed_changed
                if should_embed and representation.indexable:
                    response = EmbeddingIndexService(
                        self.db, self.settings, self.model_gateway
                    ).build_for_representation_ids([representation.representation_id])
                    if response.embedded_count == 0:
                        raise ValueError("No embedding was created for enriched representation.")
                self._activate_representation(representation)
                changed_representation_ids.append(representation.representation_id)
            except Exception as exc:
                if representation is None:
                    self.db.add(self._failed_representation(item, str(exc)))
                else:
                    representation.status = "failed"
                    representation.indexable = False
                    representation.error_message = str(exc)
                failed_count += 1
            self.db.commit()

        updated_representations = self._representations_for_evidence(
            [item.evidence_id for item in all_multimodal]
        )
        remaining_count = sum(
            1
            for item in all_multimodal
            if self._needs_enrichment(item, updated_representations, True)
        )
        return MultimodalEnrichResponse(
            paper_id=paper.paper_id,
            enriched_count=len(changed_representation_ids),
            reembedded=reembed or reembed_changed,
            processed_count=len(evidence),
            changed_representation_ids=changed_representation_ids,
            remaining_count=remaining_count,
            failed_count=failed_count,
        )

    def _representations_for_evidence(
        self, evidence_ids: list[str]
    ) -> list[EvidenceRepresentation]:
        if not evidence_ids:
            return []
        return self.db.scalars(
            select(EvidenceRepresentation)
            .where(EvidenceRepresentation.evidence_id.in_(evidence_ids))
            .order_by(EvidenceRepresentation.representation_id)
        ).all()

    def _needs_enrichment(
        self,
        evidence: EvidenceUnit,
        representations: list[EvidenceRepresentation],
        resume: bool,
    ) -> bool:
        if not resume:
            return True
        existing = [item for item in representations if item.evidence_id == evidence.evidence_id]
        return not any(item.status == "success" and item.repr_type != "weak" for item in existing)

    def _proxy(
        self,
        evidence: EvidenceUnit,
        all_evidence: list[EvidenceUnit],
        all_representations: list[EvidenceRepresentation],
        paper: Paper,
    ) -> tuple[str, dict, str]:
        if evidence.modality == "table":
            text, metadata = self._table_proxy(evidence)
            return text, metadata, "table_summary"
        if evidence.modality == "formula":
            text, metadata = self._formula_proxy(evidence)
            return text, metadata, "formula_explain"
        text, metadata = self._figure_proxy(evidence, all_evidence, all_representations, paper)
        repr_type = "figure_vision" if metadata.get("method") == "vision" else "figure_caption"
        return text, metadata, repr_type

    def _table_proxy(self, evidence: EvidenceUnit) -> tuple[str, dict]:
        text = self._flatten_json(evidence.content)
        return text, {
            "type": "table",
            "method": "rules",
            "embedding_text": text,
            "table": {"kept_in_content": True},
        }

    def _formula_proxy(self, evidence: EvidenceUnit) -> tuple[str, dict]:
        system = (
            "Explain a paper equation for retrieval. Return JSON with optional fields: "
            "latex, summary_zh, summary_en, variables, role_in_paper, keywords, embedding_text."
        )
        user = json.dumps({"equation": evidence.content}, ensure_ascii=False)
        try:
            data = self.model_gateway.complete_json(system, user)
            explanation = (
                data.get("embedding_text")
                or data.get("summary_zh")
                or data.get("explanation")
                or data.get("text")
                or data.get("summary")
            )
            if isinstance(explanation, str) and explanation.strip():
                data.update({"type": "formula", "method": "llm"})
                return explanation.strip(), data
        except (ModelGatewayError, NotImplementedError, ValueError, TypeError):
            pass
        text = f"Equation: {evidence.content}"
        return text, {
            "type": "formula",
            "method": "fallback",
            "latex": evidence.content,
            "summary_zh": text,
            "embedding_text": text,
        }

    def _figure_proxy(
        self,
        evidence: EvidenceUnit,
        all_evidence: list[EvidenceUnit],
        all_representations: list[EvidenceRepresentation],
        paper: Paper,
    ) -> tuple[str, dict]:
        caption = self._active_text(evidence.evidence_id, all_representations) or evidence.content
        context = self._nearby_text(evidence, all_evidence, all_representations)
        base = " ".join(part for part in [caption, context] if part).strip()
        metadata = {
            "type": "figure",
            "method": "caption_context",
            "summary_zh": base or evidence.content,
            "embedding_text": base or evidence.content,
        }
        image_path = self._image_path(evidence, paper)
        if image_path:
            try:
                description = self.model_gateway.describe_image(image_path, base)
                if description.strip():
                    return description.strip(), {
                        "type": "figure",
                        "method": "vision",
                        "image_path": image_path,
                        "figure_type": "unknown",
                        "summary_zh": description.strip(),
                        "key_observations": [description.strip()],
                        "axis_info": {},
                        "related_claim": self._figure_reference_sentence(
                            evidence, all_evidence, all_representations
                        ),
                        "limitations": "",
                        "embedding_text": description.strip(),
                    }
            except (ModelGatewayError, NotImplementedError, ValueError, TypeError) as exc:
                metadata["vision_error"] = str(exc)
                metadata["image_path"] = image_path
        return base or evidence.content, metadata

    def _new_representation(
        self, evidence: EvidenceUnit, repr_type: str, text: str, metadata: dict
    ) -> EvidenceRepresentation:
        text_hash = self._text_hash(text)
        return EvidenceRepresentation(
            representation_id=f"{evidence.evidence_id}_{repr_type}_{text_hash[:12]}",
            evidence_id=evidence.evidence_id,
            repr_type=repr_type,
            text=text,
            model_name=self._model_name_for(evidence),
            prompt_version="v1",
            text_hash=text_hash,
            status="success",
            is_active=False,
            indexable=repr_type != "figure_caption",
            error_message=None,
            representation_metadata=metadata,
        )

    def _failed_representation(self, evidence: EvidenceUnit, error: str) -> EvidenceRepresentation:
        text = self._fallback_text(evidence)
        text_hash = self._text_hash(text)
        return EvidenceRepresentation(
            representation_id=f"{evidence.evidence_id}_failed_{text_hash[:12]}",
            evidence_id=evidence.evidence_id,
            repr_type="enriched",
            text=text,
            model_name=self._model_name_for(evidence),
            prompt_version="v1",
            text_hash=text_hash,
            status="failed",
            is_active=False,
            indexable=False,
            error_message=error,
            representation_metadata={"type": evidence.modality},
        )

    def _activate_representation(self, representation: EvidenceRepresentation) -> None:
        existing = self.db.scalars(
            select(EvidenceRepresentation).where(
                EvidenceRepresentation.evidence_id == representation.evidence_id,
                EvidenceRepresentation.is_active.is_(True),
            )
        ).all()
        for item in existing:
            item.is_active = False
        representation.is_active = True

    def _model_name_for(self, evidence: EvidenceUnit) -> str | None:
        if evidence.modality == "figure":
            return self.settings.vision_model
        if evidence.modality == "formula":
            return self.settings.llm_model
        return None

    def _active_text(
        self, evidence_id: str, representations: list[EvidenceRepresentation]
    ) -> str:
        for item in representations:
            if item.evidence_id == evidence_id and item.is_active and item.status == "success":
                return item.text
        return ""

    def _fallback_text(self, evidence: EvidenceUnit) -> str:
        return evidence.content or evidence.evidence_id

    def _text_hash(self, text: str) -> str:
        return sha256(text.encode("utf-8")).hexdigest()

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

    def _nearby_text(
        self,
        evidence: EvidenceUnit,
        all_evidence: list[EvidenceUnit],
        all_representations: list[EvidenceRepresentation],
    ) -> str:
        if evidence.page is None:
            return ""
        same_page = [
            item
            for item in all_evidence
            if item.modality == "text"
            and item.page == evidence.page
            and item.evidence_id != evidence.evidence_id
        ]
        nearby = []
        for item in same_page:
            if item.block_order is not None and evidence.block_order is not None:
                if abs(item.block_order - evidence.block_order) > 2:
                    continue
            text = self._active_text(item.evidence_id, all_representations)
            if text:
                nearby.append(text)
        return " ".join(nearby[:4])[:1200]

    def _figure_reference_sentence(
        self,
        evidence: EvidenceUnit,
        all_evidence: list[EvidenceUnit],
        all_representations: list[EvidenceRepresentation],
    ) -> str:
        caption = self._active_text(evidence.evidence_id, all_representations) or evidence.content
        match = re.search(r"(?:fig(?:ure)?\.?|图)\s*([0-9]+)", caption, flags=re.IGNORECASE)
        if match is None:
            return ""
        number = re.escape(match.group(1))
        pattern = re.compile(rf"(?:fig(?:ure)?\.?\s*{number}|图\s*{number}|图{number})", re.I)
        for item in all_evidence:
            if item.modality != "text":
                continue
            text = self._active_text(item.evidence_id, all_representations)
            sentences = re.split(r"(?<=[。！？.!?])\s+", text)
            for sentence in sentences:
                if pattern.search(sentence):
                    return sentence[:500]
        return ""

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
