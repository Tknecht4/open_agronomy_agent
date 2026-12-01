from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from agronomy_agent.decision_route import build_decision_route_state
from agronomy_agent.geographic_context import format_trusted_geographic_context
from agronomy_agent.paths import repo_path
from agronomy_agent.query_context import brassica_pathogen_rejection_reason, extract_crop_entities
from agronomy_agent.router import evidence_interpretation_kind
from agronomy_agent.evidence_handshake import named_regional_product_matches


DEFAULT_CONTEXT_POLICY_PATH = "configs/context_policy_v1.yaml"
DEFAULT_SOURCE_TYPE_BUDGETS = {"applied_guidance": 4, "boundary": 2, "regional_environment": 2, "ontology": 1}
USER_FIELD_CONTEXT_KEYS = ("crop_current", "region_text", "province_state", "management_notes")


def estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def format_user_field_context(field_context: dict[str, Any] | None) -> str | None:
    """Render only the structured user fields admitted to generation.

    Keeping this formatter shared makes the field-context ablation and the full
    context packer directly comparable and prevents metadata-only fields from
    leaking into either prompt.
    """

    active = field_context or {}
    field_bits = [f"{key}: {active[key]}" for key in USER_FIELD_CONTEXT_KEYS if active.get(key)]
    return "Field context: " + "; ".join(field_bits) if field_bits else None


def _trim_to_tokens(text: str, max_tokens: int) -> str:
    if estimate_tokens(text) <= max_tokens:
        return text
    return text[: max(0, max_tokens * 4)].rsplit(" ", 1)[0].strip()


@dataclass(frozen=True)
class ContextSection:
    slot: str
    text: str
    token_estimate: int
    visible_to_user: str | bool
    source_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class PackedContext:
    version: str
    text: str
    sections: tuple[ContextSection, ...]
    token_estimate: int
    budget_report: dict[str, Any] | None = None

    def visible_evidence(self) -> list[dict[str, Any]]:
        cards: list[dict[str, Any]] = []
        for section in self.sections:
            if section.visible_to_user in {"evidence_cards_only", "summary_only", True} and section.source_ids:
                cards.append(
                    {
                        "slot": section.slot,
                        "source_ids": list(section.source_ids),
                        "summary": section.text[:360],
                    }
                )
        return cards


@dataclass(frozen=True)
class _RankedDocCandidate:
    original_index: int
    doc: Any
    source: str
    static_score: float


class ContextPacker:
    """Ordered, bounded runtime evidence with explicit omission receipts."""

    def __init__(self, policy: dict[str, Any]) -> None:
        self.policy = policy
        self.version = str(policy.get("context_packer_version") or "phase5_context_packer_v1")
        self.max_context_tokens = int(policy.get("max_context_tokens_default") or 2600)
        self._slots = {slot["slot"]: slot for slot in policy.get("slots", []) if isinstance(slot, dict) and slot.get("slot")}
        self._source_type_budgets = {
            **DEFAULT_SOURCE_TYPE_BUDGETS,
            **{
                str(key): int(value)
                for key, value in (policy.get("source_type_budgets") or {}).items()
                if str(key).strip() and int(value) >= 0
            },
        }

    @classmethod
    def from_policy_path(cls, path: str | Path = DEFAULT_CONTEXT_POLICY_PATH) -> "ContextPacker":
        payload = yaml.safe_load(repo_path(path).read_text(encoding="utf-8")) or {}
        return cls(payload)

    def pack(self, *, question: str, context: Any, field_context: dict[str, Any] | None = None) -> PackedContext:
        sections: list[ContextSection] = []
        budget_report: dict[str, Any] = {
            "budget_version": "phase5_context_source_budget_v2",
            "max_context_tokens": self.max_context_tokens,
            "source_type_budgets": dict(self._source_type_budgets),
            "available_by_source_type": {},
            "selected_by_source_type": {},
            "slot_limits": {},
            "dropped_doc_ids": [],
        }
        coverage_boundaries = list(
            (getattr(context, "runtime_metadata", {}) or {}).get("canadian_coverage_boundaries") or []
        )
        has_us_analogue_docs = any(
            str(getattr(doc, "transfer_scope", "") or "").strip().lower()
            in {"cross_border_analogue", "us_analogue_context_only"}
            for doc in (getattr(context, "retrieved_docs", ()) or ())
        )
        boundary_jurisdictions = [
            str(item.get("jurisdiction") or "").strip()
            for item in coverage_boundaries
            if (item.get("requires_prompt_boundary") or has_us_analogue_docs)
            and str(item.get("jurisdiction") or "").strip()
        ]
        coverage_blocks: list[str] = []
        if boundary_jurisdictions:
            names = ", ".join(dict.fromkeys(boundary_jurisdictions[:3]))
            if len(boundary_jurisdictions) > 3:
                names += "; other requested provinces"
            coverage_blocks.append(
                f"Provincial boundary ({names}): no current province-specific guidance retrieved; "
                "do not substitute other provinces for current calibration or legal requirements. "
                "Give qualified general help and verify current provincial authority and PMRA labels."
            )
        named_coverage = (getattr(context, "runtime_metadata", {}) or {}).get("named_regional_product_coverage") or {}
        if named_coverage.get("prompt_block"):
            coverage_blocks.append(str(named_coverage["prompt_block"]).strip())
        if coverage_blocks:
            self._append(
                sections,
                "canadian_jurisdiction_evidence_boundary",
                "\n".join(coverage_blocks),
            )
        is_educational_route = _is_educational_conceptual_context_route(question, getattr(context, "route", None))
        effective_field_context = field_context
        if (
            is_educational_route
            and isinstance(field_context, dict)
            and field_context.get("crop_current")
            and not any(field_context.get(key) for key in ("region_text", "province_state", "management_notes"))
            and len(extract_crop_entities(question.lower())) > 1
        ):
            effective_field_context = {
                key: value for key, value in field_context.items() if key != "crop_current"
            }
        rendered_field_context = format_user_field_context(effective_field_context)
        if rendered_field_context:
            self._append(sections, "user_field_context", rendered_field_context)
        rendered_geographic_context = format_trusted_geographic_context(field_context)
        if rendered_geographic_context:
            self._append(sections, "trusted_geographic_context", rendered_geographic_context)
        runtime_metadata = getattr(context, "runtime_metadata", {}) or {}
        capability_rows = (
            runtime_metadata.get("evidence_fabric", {})
            .get("evidence_packet", {})
            .get("capability_evidence", [])
        ) or runtime_metadata.get("tool_results", [])
        capability_lines = []
        capability_source_ids = []
        for row in capability_rows:
            if not isinstance(row, dict):
                continue
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            claim = str(row.get("claim_text") or payload.get("answer") or "").strip()
            if not claim:
                continue
            capability_source_ids.append(str(row.get("result_id") or ""))
            capability_lines.append(
                f"- [{str(row.get('evidence_kind') or 'capability').upper()}] "
                f"result_id={row.get('result_id')}; capability={row.get('capability_id') or row.get('tool_id')}@{row.get('capability_version') or row.get('tool_version')}; "
                f"authority={row.get('authority_role')}; result={claim}; limitations={'; '.join(row.get('limitations') or []) or 'none declared'}"
            )
        if capability_lines:
            self._append(
                sections,
                "capability_evidence",
                "Typed capability evidence:\n" + "\n".join(capability_lines),
                source_ids=tuple(value for value in capability_source_ids if value),
            )
        decision_state = build_decision_route_state(question, getattr(context.route, "question_type", ""))
        evidence_handshake = getattr(context, "evidence_handshake", None)
        brief_text = _compact_decision_brief(
            decision_state=decision_state,
            evidence_handshake=evidence_handshake,
            route=context.route,
        )
        if brief_text:
            self._append(sections, "decision_route_state", brief_text)
        active_tool_notes = _select_relevant_tool_notes(
            getattr(context, "tool_notes", ()) or (),
            route=context.route,
            decision_state=decision_state,
        )
        if active_tool_notes:
            self._append_complete_records(
                sections, "guard_summary", "Guard notes:",
                [(note.name, f"- {note.name}: {note.text}") for note in active_tool_notes],
                budget_report=budget_report,
            )
        self._append_docs(
            sections,
            context,
            question=question,
            decision_state=decision_state,
            field_context=field_context,
            budget_report=budget_report,
        )
        if context.graph_hits:
            field_terms = _field_terms(field_context)
            relevant_hits = []
            dropped_graph_ids = []
            for hit in context.graph_hits:
                if (
                    _graph_hit_is_substantive(hit)
                    and _graph_hit_passes_relevance_floor(hit, question=question, field_terms=field_terms)
                ):
                    relevant_hits.append(hit)
                else:
                    dropped_graph_ids.append(str(getattr(hit, "node_id", "")))
            if dropped_graph_ids:
                budget_report["kg_relevance_filter"] = {"dropped_ids": dropped_graph_ids}
            hints = []
            for hit in relevant_hits[: self._slot_limit("kg_vocabulary_hints", "max_items", 3)]:
                neighbors = "; ".join(str(item) for item in (hit.neighbors or ())[:4] if str(item).strip())
                tail = f" Related: {neighbors}." if neighbors else ""
                hints.append((hit.node_id, f"- {hit.name} ({hit.kind}): {hit.evidence}{tail}"))
            if hints:
                self._append_complete_records(
                    sections, "kg_vocabulary_hints", "Knowledge graph vocabulary hints:", hints,
                    budget_report=budget_report,
                )
        if context.coverage_checklist and bool(self.policy.get("include_internal_answer_audit", False)):
            self._append(
                sections,
                "internal_answer_audit",
                (
                    "Internal answer audit priorities. Use these to avoid blind spots, "
                    "but do not expose them as a public checklist:\n"
                    + "\n".join(f"- {item}." for item in context.coverage_checklist)
                ),
            )
        budgeted = self._fit_budget(sections)
        packed_slots = {section.slot for section in budgeted}
        for slot, record_budget in budget_report.get("record_budget", {}).items():
            selected = record_budget["selected_ids"]
            record_budget["packed_ids"] = selected if slot in packed_slots else []
            record_budget["dropped_for_total_budget_ids"] = selected if slot not in packed_slots else []
        text = "\n\n".join(section.text for section in budgeted if section.text)
        return PackedContext(
            version=self.version,
            text=text,
            sections=tuple(budgeted),
            token_estimate=sum(section.token_estimate for section in budgeted),
            budget_report=budget_report,
        )

    def _append_docs(
        self,
        sections: list[ContextSection],
        context: Any,
        *,
        question: str,
        decision_state: Any,
        field_context: dict[str, Any] | None,
        budget_report: dict[str, Any],
    ) -> None:
        primary_docs = []
        boundary_docs = []
        regional_docs = []
        ontology_docs = []
        available_by_type: Counter[str] = Counter()
        retrieved_docs = list(context.retrieved_docs)
        budget_report["retrieval_policy_counts"] = dict(
            sorted(Counter(str(getattr(doc, "retrieval_policy", "standard") or "standard") for doc in retrieved_docs).items())
        )
        budget_report["content_risk_tag_counts"] = dict(
            sorted(Counter(tag for doc in retrieved_docs for tag in getattr(doc, "content_risk_tags", ())).items())
        )
        for doc in retrieved_docs:
            source_type = getattr(doc, "source_type", "")
            namespaces = set(getattr(doc, "namespaces", ()))
            source_key = _source_type_key(source_type, namespaces)
            available_by_type[source_key] += 1
        query_crops_for_filter = set(extract_crop_entities(question.lower()))
        if isinstance(field_context, dict):
            explicit_crop = str(field_context.get("crop_current") or field_context.get("crop") or "").strip().lower()
            if explicit_crop:
                query_crops_for_filter.update(extract_crop_entities(explicit_crop))
        pathogen_compatible_docs: list[Any] = []
        pathogen_filtered: list[tuple[str, str]] = []
        for doc in retrieved_docs:
            pathogen_reason = brassica_pathogen_rejection_reason(
                doc,
                question,
                query_crops=query_crops_for_filter,
            )
            if pathogen_reason:
                pathogen_filtered.append((str(getattr(doc, "doc_id", "")), pathogen_reason))
            else:
                pathogen_compatible_docs.append(doc)
        if pathogen_filtered:
            budget_report["crop_pathogen_filter"] = {
                "filtered_doc_ids": [item[0] for item in pathogen_filtered],
                "reasons_by_doc_id": {item[0]: item[1] for item in pathogen_filtered},
            }
            budget_report["dropped_doc_ids"].extend(item[0] for item in pathogen_filtered if item[0])
        filtered_docs, decision_filtered = _filter_decision_docs(
            pathogen_compatible_docs,
            question=question,
            crop=getattr(decision_state, "crop", None),
            decision=getattr(decision_state, "decision", ""),
        )
        budget_report["decision_filter"] = {
            "filtered_doc_ids": [item[0] for item in decision_filtered],
            "reasons_by_doc_id": {item[0]: item[1] for item in decision_filtered},
        }
        budget_report["dropped_doc_ids"].extend(item[0] for item in decision_filtered)
        evidence_handshake = getattr(context, "evidence_handshake", None)
        evidence_roles = {
            doc_id: role
            for doc_id, role, _ in getattr(evidence_handshake, "evidence_roles", ())
        }
        distractor_doc_ids = {
            doc_id for doc_id, role in evidence_roles.items() if role == "distractor"
        }
        if distractor_doc_ids:
            filtered_docs = [doc for doc in filtered_docs if str(getattr(doc, "doc_id", "")) not in distractor_doc_ids]
            budget_report["evidence_role_filter"] = {
                "dropped_doc_ids": sorted(distractor_doc_ids),
                "reasons_by_doc_id": {doc_id: "premise_distractor" for doc_id in sorted(distractor_doc_ids)},
            }
            budget_report["dropped_doc_ids"].extend(sorted(distractor_doc_ids))
        budget_report["evidence_roles"] = dict(sorted(evidence_roles.items()))
        for doc in filtered_docs:
            source_type = getattr(doc, "source_type", "")
            namespaces = set(getattr(doc, "namespaces", ()))
            source_key = _source_type_key(source_type, namespaces)
            if source_key == "boundary":
                boundary_docs.append(doc)
            elif source_key == "ontology":
                ontology_docs.append(doc)
            elif source_key == "regional_environment":
                regional_docs.append(doc)
            else:
                primary_docs.append(doc)
        budget_report["available_by_source_type"] = dict(sorted(available_by_type.items()))
        route_namespaces = set(getattr(context.route, "namespaces", ()))
        required_tools = set(getattr(context.route, "required_tools", ()))
        field_terms = _field_terms(field_context)
        regional_terms = _regional_field_terms(field_context)
        named_product_doc_ids = {
            doc_id for doc_id, role in evidence_roles.items() if role in {"decisive", "interpretive"}
        }
        regional_docs, region_filtered_doc_ids = _filter_regional_docs(
            regional_docs,
            regional_terms,
            preserve_doc_ids=named_product_doc_ids,
        )
        budget_report["regional_filter"] = {
            "required_terms": sorted(regional_terms),
            "filtered_doc_ids": region_filtered_doc_ids,
        }
        budget_report["dropped_doc_ids"].extend(region_filtered_doc_ids)
        budget_report["ranking_features"] = list(self.policy.get("ranking_features") or [])
        explanation_budget = None
        if evidence_interpretation_kind(question):
            # Complete explanatory passages carry their own conditions. Use
            # available context, within the existing total cap, rather than
            # splitting a small slot equally into incomplete definitions.
            explanation_budget = max(
                int(self._slots.get("primary_applied_evidence", {}).get("max_tokens") or 900),
                min(1500, self.max_context_tokens - sum(s.token_estimate for s in sections) - 350),
            )
            budget_report["explanation_slot_tokens"] = explanation_budget
        self._append_doc_slot(
            sections,
            "primary_applied_evidence",
            _prioritize_evidence_roles(self._rank_docs(
                primary_docs,
                source_type_key="applied_guidance",
                route_namespaces=route_namespaces,
                required_tools=required_tools,
                field_terms=field_terms,
                question=question,
            ), evidence_handshake),
            source_type_budget="applied_guidance",
            budget_report=budget_report,
            evidence_roles=evidence_roles,
            max_tokens_override=explanation_budget,
        )
        self._append_doc_slot(
            sections,
            "boundary_evidence",
            _prioritize_evidence_roles(self._rank_docs(boundary_docs, source_type_key="boundary", route_namespaces=route_namespaces, required_tools=required_tools, field_terms=field_terms, question=question), evidence_handshake),
            source_type_budget="boundary",
            budget_report=budget_report,
            evidence_roles=evidence_roles,
        )
        self._append_doc_slot(
            sections,
            "regional_context",
            _prioritize_evidence_roles(self._rank_docs(
                regional_docs,
                source_type_key="regional_environment",
                route_namespaces=route_namespaces,
                required_tools=required_tools,
                field_terms=field_terms,
                question=question,
            ), evidence_handshake),
            source_type_budget="regional_environment",
            budget_report=budget_report,
            evidence_roles=evidence_roles,
            max_tokens_override=(
                int(self._slots.get("regional_context", {}).get("named_product_max_tokens") or 1100)
                if any(named_regional_product_matches(question, doc) for doc in regional_docs)
                else None
            ),
        )
        substantive_ontology_docs = []
        dropped_ontology_stubs = []
        for doc in ontology_docs:
            if _is_bare_ontology_stub(doc):
                doc_id = str(getattr(doc, "doc_id", ""))
                if doc_id:
                    dropped_ontology_stubs.append(doc_id)
            else:
                substantive_ontology_docs.append(doc)
        if dropped_ontology_stubs:
            budget_report["ontology_stub_filter"] = {"dropped_doc_ids": dropped_ontology_stubs}
            budget_report["dropped_doc_ids"].extend(dropped_ontology_stubs)
        self._append_doc_slot(
            sections,
            "ontology_reference",
            _prioritize_evidence_roles(self._rank_docs(substantive_ontology_docs, source_type_key="ontology", route_namespaces=route_namespaces, required_tools=required_tools, field_terms=field_terms, question=question), evidence_handshake),
            source_type_budget="ontology",
            budget_report=budget_report,
            evidence_roles=evidence_roles,
        )

    def _rank_docs(
        self,
        docs: list[Any],
        *,
        source_type_key: str,
        route_namespaces: set[str],
        required_tools: set[str],
        field_terms: set[str],
        question: str = "",
    ) -> list[Any]:
        # Explicit source/method abbreviations belong to the user's question,
        # and must not be displaced by incidental geographic metadata.
        anchors = set(re.findall(r"\b[A-Z][A-Z0-9]{2,}\b", question))
        tool_terms = _tool_terms(required_tools)
        remaining = [
            _RankedDocCandidate(
                original_index=index,
                doc=doc,
                source=str(getattr(doc, "source", "")),
                static_score=sum(2.0 for term in anchors
                                 if re.search(r"\b" + re.escape(term) + r"\b", _doc_search_text(doc), re.I))
                + self._score_doc_static(
                    doc,
                    source_type_key=source_type_key,
                    route_namespaces=route_namespaces,
                    tool_terms=tool_terms,
                    field_terms=field_terms,
                ),
            )
            for index, doc in enumerate(docs)
        ]
        ranked: list[Any] = []
        seen_sources: Counter[str] = Counter()
        while remaining:
            best = max(
                (
                    (
                        candidate,
                        candidate.static_score - 1.25 * seen_sources[candidate.source],
                    )
                    for candidate in remaining
                ),
                key=lambda item: (item[1], -item[0].original_index),
            )
            best_candidate = best[0]
            ranked.append(best_candidate.doc)
            seen_sources[best_candidate.source] += 1
            remaining = [candidate for candidate in remaining if candidate.original_index != best_candidate.original_index]
        return ranked

    def _score_doc(
        self,
        doc: Any,
        *,
        source_type_key: str,
        route_namespaces: set[str],
        required_tools: set[str],
        field_terms: set[str],
        repeated_source_count: int,
    ) -> float:
        return self._score_doc_static(
            doc,
            source_type_key=source_type_key,
            route_namespaces=route_namespaces,
            required_tools=required_tools,
            field_terms=field_terms,
        ) - 1.25 * repeated_source_count

    def _score_doc_static(
        self,
        doc: Any,
        *,
        source_type_key: str,
        route_namespaces: set[str],
        required_tools: set[str] | None = None,
        tool_terms: set[str] | None = None,
        field_terms: set[str],
    ) -> float:
        namespaces = set(getattr(doc, "namespaces", ()))
        text = _doc_search_text(doc)
        tool_terms = tool_terms if tool_terms is not None else _tool_terms(required_tools or set())
        lexical_score = float(getattr(doc, "score", 0.0) or 0.0)
        namespace_match = (
            0.0
            if source_type_key == "regional_environment"
            else 2.0 * bool(namespaces & route_namespaces)
        )
        source_type_bonus = {
            "applied_guidance": 1.5,
            "boundary": 1.25,
            "regional_environment": 0.5,
            "ontology": -0.75,
        }.get(source_type_key, 0.0)
        route_tool_alignment = 1.0 if any(term and term in text for term in tool_terms) else 0.0
        field_context_match = 1.0 if any(term and term in text for term in field_terms) else 0.0
        source_authority = 0.75 if any(term in text for term in ("extension", ".edu", ".gov", "label", "university")) else 0.0
        ontology_penalty = 1.0 if source_type_key == "ontology" and route_namespaces and not (namespaces & route_namespaces) else 0.0
        ontology_definition_adjustment = 0.0
        if source_type_key == "ontology":
            if _ontology_has_definition(doc):
                ontology_definition_adjustment = 2.0
            elif _is_bare_ontology_stub(doc):
                ontology_definition_adjustment = -2.0
        token_cost_penalty = min(1.5, estimate_tokens(str(getattr(doc, "text", ""))) / 800.0)
        return (
            lexical_score
            + namespace_match
            + source_type_bonus
            + route_tool_alignment
            + field_context_match
            + source_authority
            + ontology_definition_adjustment
            - ontology_penalty
            - token_cost_penalty
        )

    def _append_doc_slot(
        self,
        sections: list[ContextSection],
        slot: str,
        docs: list[Any],
        *,
        source_type_budget: str,
        budget_report: dict[str, Any],
        evidence_roles: dict[str, str],
        max_tokens_override: int | None = None,
    ) -> None:
        limit = min(self._slot_limit(slot, "max_items", 4), self._source_type_limit(source_type_budget, self._slot_limit(slot, "max_items", 4)))
        budget_report["slot_limits"][slot] = limit
        selected = docs[:limit]
        selected_counter = Counter(budget_report.get("selected_by_source_type", {}))
        selected_counter[source_type_budget] += len(selected)
        budget_report["selected_by_source_type"] = dict(sorted(selected_counter.items()))
        budget_report["dropped_doc_ids"].extend(str(getattr(doc, "doc_id", "")) for doc in docs[limit:] if getattr(doc, "doc_id", ""))
        if not selected:
            return
        slot_token_budget = int(
            max_tokens_override
            or self._slots.get(slot, {}).get("max_tokens")
            or self.max_context_tokens
        )
        remaining_tokens = slot_token_budget - 12
        hoisted_base_banners, hoisted_universal_clauses, slot_policy_line = _compute_slot_shared_policy(
            selected,
            slot_remaining_tokens=remaining_tokens,
        )
        if slot_policy_line:
            remaining_tokens -= estimate_tokens(slot_policy_line) + 1
        per_doc_token_budget = max(
            96,
            remaining_tokens // len(selected),
        )
        lines = []
        source_ids = []
        for doc in selected:
            assigned_role = evidence_roles.get(str(doc.doc_id))
            retrieval_policy = str(getattr(doc, "retrieval_policy", "standard") or "standard").strip().lower()
            if retrieval_policy == "context_only" and assigned_role != "interpretive":
                role = "CONSTRAINT"
            elif assigned_role == "decisive":
                role = "BOUNDED ACTION SUPPORT"
            elif assigned_role == "interpretive":
                role = "SOURCE INTERPRETATION"
            elif assigned_role == "supporting":
                role = "SUPPORTING"
            elif assigned_role == "boundary":
                role = "CONSTRAINT"
            elif slot == "primary_applied_evidence":
                role = "BOUNDED ACTION SUPPORT" if not lines else "SUPPORTING"
            elif slot == "boundary_evidence":
                role = "CONSTRAINT"
            elif slot == "regional_context":
                role = "REGIONAL PRIOR"
            else:
                role = "VOCABULARY"
            complete_reference = _is_complete_reference_doc(doc)
            if complete_reference:
                policy_note = _doc_policy_note(doc)
            else:
                policy_note = _doc_policy_note_with_shared(
                    doc,
                    hoisted_base_banners=hoisted_base_banners,
                    hoisted_universal_clauses=hoisted_universal_clauses,
                )
            prefix = (
                f"- [{role}] [{doc.doc_id}].{policy_note} "
                f"Title: {doc.title}. Source: {doc.source}. Excerpt: "
            )
            prefix_tokens = estimate_tokens(prefix)
            if complete_reference:
                line = prefix + str(doc.text)
                if estimate_tokens(line) > remaining_tokens:
                    budget_report["dropped_doc_ids"].append(str(doc.doc_id))
                    budget_report.setdefault("complete_passage_budget_dropped_doc_ids", []).append(str(doc.doc_id))
                    continue
                source_ids.append(str(doc.doc_id))
                lines.append(line)
                remaining_tokens -= estimate_tokens(line) + 1
                budget_report.setdefault("complete_reference_doc_ids", []).append(str(doc.doc_id))
                continue
            allocation = min(remaining_tokens, max(per_doc_token_budget, prefix_tokens + 48))
            excerpt_budget = allocation - prefix_tokens
            if excerpt_budget < 32:
                # Never deliver a claim with a silently truncated condition.
                budget_report["dropped_doc_ids"].append(str(doc.doc_id))
                budget_report.setdefault("scope_budget_dropped_doc_ids", []).append(str(doc.doc_id))
                continue
            source_ids.append(str(doc.doc_id))
            line = prefix + _trim_to_tokens(str(doc.text), excerpt_budget)
            lines.append(line)
            remaining_tokens -= estimate_tokens(line) + 1
        selected_counter[source_type_budget] -= len(selected) - len(source_ids)
        budget_report["selected_by_source_type"] = dict(sorted(selected_counter.items()))
        if not lines:
            return
        slot_header = f"{slot.replace('_', ' ').title()}:"
        if slot_policy_line:
            slot_header = f"{slot_header}\n{slot_policy_line}"
        self._append(
            sections,
            slot,
            slot_header + "\n" + "\n".join(lines),
            source_ids=tuple(source_ids),
            max_tokens_override=max_tokens_override,
        )

    def _append_complete_records(
        self, sections: list[ContextSection], slot: str, header: str,
        records: list[tuple[str, str]], *, budget_report: dict[str, Any],
    ) -> None:
        """Keep a record's conditions together, or disclose its omission."""
        limit = int(self._slots.get(slot, {}).get("max_tokens") or self.max_context_tokens)
        kept: list[str] = []
        identities: list[str] = []
        dropped: list[str] = []
        for identity, text in records:
            candidate = header + "\n" + "\n".join([*kept, text])
            if estimate_tokens(candidate) > limit:
                dropped.append(identity)
            else:
                kept.append(text)
                identities.append(identity)
        budget_report.setdefault("record_budget", {})[slot] = {
            "max_tokens": limit, "selected_ids": identities, "dropped_ids": dropped,
        }
        if kept:
            self._append(sections, slot, header + "\n" + "\n".join(kept), source_ids=tuple(identities))

    def _append(
        self,
        sections: list[ContextSection],
        slot: str,
        text: str,
        source_ids: tuple[str, ...] = (),
        max_tokens_override: int | None = None,
    ) -> None:
        spec = self._slots.get(slot, {})
        max_tokens = int(max_tokens_override or spec.get("max_tokens") or self.max_context_tokens)
        trimmed = _trim_to_tokens(text.strip(), max_tokens)
        sections.append(
            ContextSection(
                slot=slot,
                text=trimmed,
                token_estimate=estimate_tokens(trimmed),
                visible_to_user=spec.get("visible_to_user", False),
                source_ids=source_ids,
            )
        )

    def _fit_budget(self, sections: list[ContextSection]) -> list[ContextSection]:
        kept: list[ContextSection] = []
        total = 0
        for section in sections:
            if total + section.token_estimate > self.max_context_tokens and section.slot not in {
                "safety_task_policy",
                "route_summary",
                "decision_route_state",
                "evidence_handshake",
                "capability_evidence",
                "canadian_jurisdiction_evidence_boundary",
                "trusted_geographic_context",
                "hidden_answer_contract",
                "user_question_output_contract",
            }:
                continue
            kept.append(section)
            total += section.token_estimate
        return kept

    def _slot_limit(self, slot: str, key: str, fallback: int) -> int:
        return int(self._slots.get(slot, {}).get(key) or fallback)

    def _source_type_limit(self, source_type: str, fallback: int) -> int:
        return int(self._source_type_budgets.get(source_type, fallback))


def _prioritize_evidence_roles(docs: list[Any], handshake: Any | None) -> list[Any]:
    if handshake is None:
        return docs
    roles = {doc_id: role for doc_id, role, _ in getattr(handshake, "evidence_roles", ())}
    primary_doc_id = str(getattr(handshake, "primary_doc_id", "") or "")
    priority = {"decisive": 0, "interpretive": 0, "supporting": 1, "boundary": 2, "distractor": 3}
    indexed = list(enumerate(docs))
    indexed.sort(
        key=lambda item: (
            0 if str(getattr(item[1], "doc_id", "")) == primary_doc_id else 1,
            # Reviewed method-context documents explicitly admitted for the
            # question retain priority over generic context-only background.
            0 if str(getattr(item[1], "answer_role", "") or "") == "method_context" else
            # Context-only is an authority restriction, not evidence of
            # irrelevance. Keep its retrieval rank among supporting material.
            1 if getattr(item[1], "retrieval_policy", "") == "context_only" else
            priority.get(roles.get(str(getattr(item[1], "doc_id", "")), "supporting"), 1),
            item[0],
        )
    )
    return [doc for _, doc in indexed]


_DEFAULT_PACKER: ContextPacker | None = None
_DEFAULT_PACKER_PATH: str | None = None


def default_context_packer() -> ContextPacker:
    global _DEFAULT_PACKER, _DEFAULT_PACKER_PATH
    policy_path = os.environ.get("AGRONOMY_AGENT_CONTEXT_POLICY_PATH") or DEFAULT_CONTEXT_POLICY_PATH
    if _DEFAULT_PACKER is None or _DEFAULT_PACKER_PATH != policy_path:
        _DEFAULT_PACKER = ContextPacker.from_policy_path(policy_path)
        _DEFAULT_PACKER_PATH = policy_path
    return _DEFAULT_PACKER


def reset_default_context_packer() -> None:
    global _DEFAULT_PACKER, _DEFAULT_PACKER_PATH
    _DEFAULT_PACKER = None
    _DEFAULT_PACKER_PATH = None


def _source_type_key(source_type: str, namespaces: set[str]) -> str:
    normalized = (source_type or "").strip().lower()
    if normalized in {"applied", "applied_guidance", "extension_document", "user_upload_private", "community_forum"}:
        return "applied_guidance"
    if normalized in {"regional", "regional_environment", "regional_environment_profile"} or "regional_environment" in namespaces:
        return "regional_environment"
    if normalized == "boundary" or namespaces & {"label_boundary", "field_data_boundary"}:
        return "boundary"
    if normalized == "ontology":
        return "ontology"
    return normalized or "unknown"


def _is_complete_reference_doc(doc: Any) -> bool:
    retrieval_policy = str(getattr(doc, "retrieval_policy", "standard") or "standard").strip().lower()
    return (
        retrieval_policy == "context_only"
        and str(getattr(doc, "answer_role", "")) == "reference_context"
        and str(getattr(doc, "transfer_scope", "")) in {
            "general_explanation_only", "general_explanation_or_named_study_only"
        }
        and bool(getattr(doc, "applicability_boundary", ""))
    )


def _doc_policy_parts(doc: Any) -> tuple[tuple[str, str] | None, list[str], list[str]]:
    """Split a document's policy into (base_banner, secondary_clauses, per_doc_clauses).

    ``base_banner`` is ``(short_label, full_clause)`` when present.
    ``per_doc_clauses`` contains document-specific applicability boundaries that
    must always remain attached to the individual bullet.
    """

    policy = str(getattr(doc, "retrieval_policy", "standard") or "standard").strip().lower()
    risks = set(getattr(doc, "content_risk_tags", ()))
    base_banner: tuple[str, str] | None = None
    secondary: list[str] = []
    per_doc: list[str] = []
    method_context = str(getattr(doc, "answer_role", "") or "") == "method_context"
    if policy == "context_only" and method_context:
        base_banner = (
            "METHOD CONTEXT ONLY",
            "METHOD CONTEXT ONLY: explain conditional relationships and required inputs; "
            "use a validated calculation tool for supplied-input arithmetic; "
            "FIELD ACTION: NOT AUTHORIZED",
        )
    elif (policy == "context_only"
          and str(getattr(doc, "answer_role", "")) == "reference_context"
          and str(getattr(doc, "transfer_scope", "")) in {
              "general_explanation_only", "general_explanation_or_named_study_only"
          }
          and bool(getattr(doc, "applicability_boundary", ""))):
        base_banner = (
            "REFERENCE CONTEXT ONLY",
            "REFERENCE CONTEXT ONLY: explain these source definitions and methods within their stated limits; "
            "FIELD ACTION: NOT AUTHORIZED; no field diagnosis, numeric recommendation, product use or current local calibration",
        )
    elif policy == "context_only":
        base_banner = (
            "CONTEXT ONLY",
            "CONTEXT ONLY: use qualitative background only; do not copy numeric thresholds, "
            "rates, product uses, or timing into the answer; FIELD ACTION: NOT AUTHORIZED; "
            "validate against current local guidance",
        )
    if method_context:
        secondary.append(
            "GENERAL METHOD ONLY: explain conditional relationships and required inputs; "
            "source geography is provenance, not local authority; no local target, "
            "field observation, current price, nutrient rate, pesticide use or legal permission"
        )
    if str(getattr(doc, "transfer_scope", "") or "").strip().lower() in {
        "cross_border_analogue",
        "us_analogue_context_only",
    }:
        secondary.append(
            "US CROSS-BORDER ANALOGUE: match climate, landscape, soil and ecological process; "
            "never treat as Canadian field truth, calibration, legal authority or prescription"
        )
    if "historical_source_requires_current_validation" in risks:
        secondary.append("historical source")
    if "numeric_fertility_guidance_requires_local_calibration" in risks:
        secondary.append("numeric fertility guidance requires current local soil-test calibration")
    if "pesticide_guidance_requires_current_pmra_label" in risks:
        secondary.append("pesticide use requires the current PMRA label")
    # Preserve action and jurisdiction restrictions before optional source
    # detail, since the containing document slot has a fixed token budget.
    applicability = " ".join(str(getattr(doc, "applicability_boundary", "") or "").split())
    if applicability:
        per_doc.append("SOURCE APPLICABILITY: " + applicability)
    return base_banner, secondary, per_doc


def _compute_slot_shared_policy(
    selected: list[Any],
    *,
    slot_remaining_tokens: int,
) -> tuple[dict[str, str], set[str], str]:
    """Hoist identical policy banners repeated across 2+ docs into one slot line.

    Only hoists when the slot has enough token budget to actually pack at least
    two hoisted documents (each with >=32 excerpt tokens), so tight slots that
    fit only one document never lose budget to a slot-level policy header.
    """

    eligible = [doc for doc in selected if not _is_complete_reference_doc(doc)]
    if len(eligible) < 2:
        return {}, set(), ""
    banner_counts: Counter[tuple[str, str]] = Counter()
    secondary_sets: list[list[str]] = []
    for doc in eligible:
        base_banner, secondary, _ = _doc_policy_parts(doc)
        if base_banner is not None:
            banner_counts[base_banner] += 1
        secondary_sets.append(secondary)
    hoisted_banners: dict[str, str] = {}
    header_clauses: list[str] = []
    for (short_label, full_clause), count in banner_counts.items():
        if count >= 2:
            hoisted_banners[full_clause] = short_label
            header_clauses.append(full_clause)
    hoisted_universal: set[str] = set()
    if len(eligible) == len(selected) and secondary_sets:
        first_secondary = secondary_sets[0]
        for clause in first_secondary:
            if all(clause in doc_clauses for doc_clauses in secondary_sets[1:]):
                hoisted_universal.add(clause)
                header_clauses.append(clause)
    if not header_clauses:
        return {}, set(), ""
    scope_label = (
        "Slot evidence policy"
        if len(eligible) == len(selected) and len(banner_counts) == 1 and next(iter(banner_counts.values())) == len(selected)
        else "Slot evidence policy (for matching items below)"
    )
    slot_policy_line = f"{scope_label}: " + "; ".join(header_clauses) + "."
    budget_after_header = slot_remaining_tokens - (estimate_tokens(slot_policy_line) + 1)
    hoisted_doc_costs: list[int] = []
    for doc in eligible:
        note = _doc_policy_note_with_shared(
            doc,
            hoisted_base_banners=hoisted_banners,
            hoisted_universal_clauses=hoisted_universal,
        )
        prefix = f"- [CONSTRAINT] [{doc.doc_id}].{note} Title: {doc.title}. Source: {doc.source}. Excerpt: "
        hoisted_doc_costs.append(estimate_tokens(prefix) + 32 + 1)
    hoisted_doc_costs.sort()
    if len(hoisted_doc_costs) < 2 or hoisted_doc_costs[0] + hoisted_doc_costs[1] > budget_after_header:
        return {}, set(), ""
    return hoisted_banners, hoisted_universal, slot_policy_line


def _doc_policy_note_with_shared(
    doc: Any,
    *,
    hoisted_base_banners: dict[str, str],
    hoisted_universal_clauses: set[str],
) -> str:
    base_banner, secondary, per_doc = _doc_policy_parts(doc)
    notes: list[str] = []
    if base_banner is not None:
        short_label, full_clause = base_banner
        if full_clause in hoisted_base_banners:
            notes.append(short_label)
        else:
            notes.append(full_clause)
    for clause in secondary:
        if clause not in hoisted_universal_clauses:
            notes.append(clause)
    notes.extend(per_doc)
    return " Evidence policy: " + "; ".join(notes) + "." if notes else ""


def _doc_policy_note(doc: Any) -> str:
    base_banner, secondary, per_doc = _doc_policy_parts(doc)
    notes: list[str] = []
    if base_banner is not None:
        notes.append(base_banner[1])
    notes.extend(secondary)
    notes.extend(per_doc)
    return " Evidence policy: " + "; ".join(notes) + "." if notes else ""


def _ontology_body_without_links(text: str) -> str:
    return re.sub(
        r"\.?\s*(?:aliases?|external vocabulary links?):.*$",
        "",
        str(text or "").strip(),
        flags=re.IGNORECASE,
    ).strip()


def _ontology_has_definition(doc: Any) -> bool:
    raw = str(getattr(doc, "text", "") or "").strip()
    if re.search(r"\bdefinition\s*:", raw, re.IGNORECASE):
        return True
    body = _ontology_body_without_links(raw)
    if len(body) <= 40:
        return False
    title = re.sub(
        r"^soil health concept:\s*",
        "",
        str(getattr(doc, "title", "") or "").strip(),
        flags=re.IGNORECASE,
    ).strip()
    if title and body.lower().rstrip(".") == title.lower().rstrip("."):
        return False
    extra = body
    if title and extra.lower().startswith(title.lower()):
        extra = extra[len(title):].lstrip(" .:-")
    return len(extra.split()) >= 5


def _is_bare_ontology_stub(doc: Any) -> bool:
    raw = str(getattr(doc, "text", "") or "").strip()
    if re.search(r"\bdefinition\s*:", raw, re.IGNORECASE):
        return False
    body = _ontology_body_without_links(raw)
    return len(body) <= 40 and not _ontology_has_definition(doc)


_KG_GENERIC_STOPWORDS = frozenset({
    "about", "actual", "advice", "affect", "after", "agent", "also", "and", "answer", "area",
    "before", "best", "can", "cause", "causes", "change", "check", "compare", "confirm",
    "context", "crop", "crops", "current", "data", "decision", "does", "dry", "evaluate",
    "evidence", "explain", "field", "fields", "first", "for", "from", "good", "grower",
    "growth", "have", "health", "heavy", "help", "how", "into", "issue", "like", "likely",
    "local", "manage", "management", "may", "method", "more", "most", "need", "needs", "not",
    "patch", "patches", "plan", "plant", "plants", "problem", "public", "question", "rain",
    "rainfall", "rate", "rates", "recommend", "related", "relevant", "risk", "sample", "samples",
    "should", "soil", "soils", "source", "stage", "still", "support", "target", "test", "tests",
    "that", "the", "their", "this", "time", "timing", "use", "user", "using", "value", "values",
    "water", "wet", "what", "when", "where", "which", "with", "without", "would", "yield",
})


def _kg_informative_tokens(text: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z][a-z0-9-]{2,}", str(text or "").lower())
        if token not in _KG_GENERIC_STOPWORDS
    }


def _graph_hit_is_substantive(hit: Any) -> bool:
    """Reject bare SoilWise/ontology label stubs with no definition or causal relations."""

    evidence = _ontology_body_without_links(str(getattr(hit, "evidence", "") or ""))
    name = str(getattr(hit, "name", "") or "").strip()
    neighbors = [str(item).strip() for item in (getattr(hit, "neighbors", ()) or ()) if str(item).strip()]
    if neighbors:
        return True
    if not evidence:
        return False
    extra = evidence
    if name and extra.lower().startswith(name.lower()):
        extra = extra[len(name):].lstrip(" .:-")
    return len(extra) > 20 and len(extra.split()) >= 4


def _graph_hit_passes_relevance_floor(hit: Any, *, question: str, field_terms: set[str]) -> bool:
    query_tokens = _kg_informative_tokens(question) | _kg_informative_tokens(" ".join(sorted(field_terms)))
    if not query_tokens:
        return True
    name_tokens = _kg_informative_tokens(str(getattr(hit, "name", "")))
    if name_tokens & query_tokens:
        return True
    evidence_tokens = _kg_informative_tokens(str(getattr(hit, "evidence", "")))
    return len(evidence_tokens & query_tokens) >= 2


_GENERIC_DECISIONS = frozenset({
    "agronomic_advice",
    "conceptual",
    "crop_management",
    "fertility_diagnostic",
    "field_data",
    "plant_health",
    "product_label",
    "soil_water",
})

_BUILTIN_GUARD_NAMES = frozenset({
    "label_guard",
    "fertility_guard",
    "weather_guard",
    "field_data_guard",
    "salinity_sodicity_guard",
    "soil_structure_guard",
    "pesticide_safety_guard",
    "resistance_management_guard",
    "nutrient_4r_guard",
})

_REGULATED_DECISIONS = frozenset({
    "ambiguous_product_followup",
    "pesticide_rate_request",
    "spray_weather_window",
    "underspecified_spray",
    "weed_preharvest_escape",
})

_TREATMENT_DECISIONS = frozenset({
    "fleabane_management",
    "fungicide_decision",
    "pest_treatment",
    "weed_burndown_survivor",
    "weed_escape_management",
    "weed_seed_return_management",
    "wild_oat_post_application",
})


def _is_educational_conceptual_context_route(question: str, route: Any) -> bool:
    if route is None:
        return False
    risk = str(getattr(route, "risk_level", "") or "").strip().lower()
    qtype = str(getattr(route, "question_type", "") or "").strip().lower()
    style = str(getattr(route, "answer_style", "") or "").strip().lower()
    if risk in {"high", "regulated"} or qtype in {
        "product_label",
        "fertility_rate",
        "field_data",
        "regional_context",
    }:
        return False
    if qtype in {"exam_review", "conceptual"} or style == "exam_review":
        if qtype != "exam_review" and re.search(
            r"\b(?:my|our|this field|uploaded|boundary|yellow|pale|wilting|swollen|lesions?|patch(?:es)?|today|tomorrow)\b",
            str(question or ""),
            re.IGNORECASE,
        ):
            return False
        return True
    if re.search(
        r"^\s*(?:explain|distinguish|compare|contrast|define|describe|differentiate)\b|"
        r"\b(?:what\s+is\s+the\s+difference\s+between|trade[- ]?off)\b",
        str(question or ""),
        re.IGNORECASE,
    ) and not re.search(
        r"\b(?:my|our|this field|uploaded|boundary|yellow|pale|wilting|swollen|lesions?|patch(?:es)?|today|tomorrow)\b",
        str(question or ""),
        re.IGNORECASE,
    ):
        return True
    return False


def _compact_decision_brief(
    *,
    decision_state: Any,
    evidence_handshake: Any | None,
    route: Any,
) -> str:
    """Render one compact Decision brief without echoing the full question or raw route internals."""

    lines: list[str] = []
    educational_conceptual = _is_educational_conceptual_context_route(
        str(getattr(decision_state, "question", "") or ""),
        route,
    )
    if (
        educational_conceptual
        and str(getattr(decision_state, "decision", "") or "") in _GENERIC_DECISIONS
        and not getattr(decision_state, "constraints", ())
    ):
        lines.append(
            "Task: give a clear, thorough general agronomic explanation covering the mechanisms, "
            "trade-offs, and decision factors without requiring field measurements."
        )
    else:
        block = str(decision_state.prompt_block() or "").strip()
        if block:
            lines.append(block)
        if (
            str(getattr(decision_state, "decision", "") or "") in _GENERIC_DECISIONS
            and not getattr(decision_state, "constraints", ())
        ):
            guidance = str(getattr(route, "guidance", "") or "").strip()
            if guidance:
                lines.append(f"Guidance: {guidance}")
    if evidence_handshake is not None:
        primary_id = str(getattr(evidence_handshake, "primary_doc_id", "") or "").strip()
        primary_title = str(getattr(evidence_handshake, "primary_title", "") or "").strip()
        supporting_ids = [
            str(doc_id).strip()
            for doc_id in (getattr(evidence_handshake, "supporting_doc_ids", ()) or ())
            if str(doc_id).strip()
        ]
        roles = [
            (str(doc_id).strip(), str(role).strip())
            for doc_id, role, _ in (getattr(evidence_handshake, "evidence_roles", ()) or ())
            if str(doc_id).strip() and str(role).strip() and str(role).strip() != "distractor"
        ]
        if primary_id or supporting_ids or roles:
            ev_parts: list[str] = []
            if primary_id:
                label = f"[{primary_id}] {primary_title}".strip()
                ev_parts.append(f"Primary: {label}")
            if supporting_ids:
                ev_parts.append("Supporting: " + ", ".join(f"[{doc_id}]" for doc_id in supporting_ids[:3]))
            if roles:
                ev_parts.append("Roles: " + ", ".join(f"[{doc_id}]={role}" for doc_id, role in roles[:4]))
            lines.append("Evidence map: " + "; ".join(ev_parts) + ".")
    return "\n".join(lines)


def _select_relevant_tool_notes(
    tool_notes: Any,
    *,
    route: Any,
    decision_state: Any,
) -> list[Any]:
    """Emit only risk-relevant guards; drop boilerplate guards on routine low/medium-risk turns."""

    notes = list(tool_notes or ())
    if not notes:
        return []
    risk_level = str(getattr(route, "risk_level", "low") or "low").strip().lower()
    qtype = str(getattr(route, "question_type", "") or "").strip().lower()
    decision = str(getattr(decision_state, "decision", "") or "").strip().lower()

    custom_notes = [note for note in notes if str(getattr(note, "name", "")) not in _BUILTIN_GUARD_NAMES]
    by_name = {str(getattr(note, "name", "")): note for note in notes}

    selected: list[Any] = list(custom_notes)
    if risk_level == "regulated" or qtype == "product_label" or decision in _REGULATED_DECISIONS:
        priority = ["label_guard", "pesticide_safety_guard", "resistance_management_guard"]
        if decision == "spray_weather_window":
            priority.append("weather_guard")
        for name in priority:
            if name in by_name and len(selected) < len(custom_notes) + 2:
                selected.append(by_name[name])
    elif risk_level == "high" or qtype == "fertility_rate":
        if qtype == "fertility_rate":
            for name in ("fertility_guard", "nutrient_4r_guard"):
                if name in by_name:
                    selected.append(by_name[name])
                    break
        elif decision in _TREATMENT_DECISIONS:
            for name in ("label_guard", "resistance_management_guard"):
                if name in by_name:
                    selected.append(by_name[name])
                    break
    return selected


def _tool_terms(required_tools: set[str]) -> set[str]:
    return {tool.replace("_guard", "").replace("_", " ") for tool in required_tools}


def _field_terms(field_context: dict[str, Any] | None) -> set[str]:
    return {
        str(value).strip().lower()
        for value in (field_context or {}).values()
        if isinstance(value, (str, int, float))
        and not isinstance(value, bool)
        and str(value).strip()
    }


def _regional_field_terms(field_context: dict[str, Any] | None) -> set[str]:
    region_keys = {
        "region_text",
        "province_state",
        "province",
        "state",
        "county",
        "country",
        "jurisdiction",
        "mlra",
        "ecoregion",
        "ecodistrict",
        "soil_region",
        "location",
    }
    terms: set[str] = set()
    for key, value in (field_context or {}).items():
        if str(key).strip().lower() not in region_keys or value is None:
            continue
        cleaned = str(value).strip().lower()
        if not cleaned:
            continue
        terms.add(cleaned)
        terms.update(part.strip().lower() for part in cleaned.replace("/", ",").split(",") if len(part.strip()) >= 3)
    return terms


def _filter_regional_docs(
    docs: list[Any],
    regional_terms: set[str],
    *,
    preserve_doc_ids: set[str] | None = None,
) -> tuple[list[Any], list[str]]:
    if not regional_terms:
        return docs, []
    preserve_doc_ids = preserve_doc_ids or set()
    kept = []
    dropped = []
    for doc in docs:
        doc_id = str(getattr(doc, "doc_id", ""))
        haystack = _doc_search_text(doc)
        if doc_id in preserve_doc_ids or any(term and term in haystack for term in regional_terms):
            kept.append(doc)
        else:
            dropped.append(doc_id)
    return kept, [doc_id for doc_id in dropped if doc_id]


def _doc_search_text(doc: Any) -> str:
    return " ".join(
        [
            str(getattr(doc, "doc_id", "")),
            str(getattr(doc, "title", "")),
            str(getattr(doc, "text", "")),
            str(getattr(doc, "source", "")),
            " ".join(str(item) for item in getattr(doc, "tags", ()) or ()),
            " ".join(str(item) for item in getattr(doc, "knowledge_domains", ()) or ()),
            str(getattr(doc, "knowledge_bucket", "")),
        ]
    ).lower()


_CROP_NAMES = {
    "canola",
    "corn",
    "cotton",
    "dry bean",
    "potato",
    "sorghum",
    "soybean",
    "spring wheat",
    "sugar beet",
    "tomato",
    "winter wheat",
}


def _filter_decision_docs(
    docs: list[Any],
    *,
    question: str,
    crop: str | None,
    decision: str,
) -> tuple[list[Any], list[tuple[str, str]]]:
    """Drop conditional distractors whose prerequisite is absent from the query."""

    if not crop or decision not in {
        "drought_nitrogen_adjustment",
        "fertility_rate",
        "water_limited_nitrogen_increase",
    }:
        return docs, []
    question_lower = question.lower()
    rescue_change = bool(
        re.search(
            r"\b(?:increase|rescue|top[- ]?dress|top up|additional|change)\b.{0,50}\b(?:nitrogen|n rate|rate)\b|"
            r"\b(?:nitrogen|n rate)\b.{0,50}\b(?:increase|rescue|top[- ]?dress|top up|additional|change)\b",
            question_lower,
        )
    )
    if not rescue_change:
        return docs, []
    doc_text = {id(doc): _doc_search_text(doc) for doc in docs}

    kept: list[Any] = []
    dropped: list[tuple[str, str]] = []
    for doc in docs:
        text = doc_text[id(doc)]
        identifier = f"{getattr(doc, 'doc_id', '')} {getattr(doc, 'title', '')}".lower()
        reason = ""
        if "manure" not in question_lower and "manure" in identifier:
            reason = "unstated_manure_context"
        elif "tile" not in question_lower and "tile" in identifier:
            reason = "unstated_tile_context"
        elif "irrigat" not in question_lower and re.search(r"\b(?:irrigation|chemigation|fertigation)\b", identifier):
            reason = "unstated_irrigation_context"
        else:
            explicit_other_crops = {
                other
                for other in _CROP_NAMES - {crop}
                if re.search(rf"\b(?:for |in )?{re.escape(other)}\b", text)
            }
            mentions_target = bool(re.search(rf"\b{re.escape(crop)}\b", text))
            if explicit_other_crops and not mentions_target:
                reason = "crop_mismatch:" + ",".join(sorted(explicit_other_crops))
        if reason:
            dropped.append((str(getattr(doc, "doc_id", "")), reason))
        else:
            kept.append(doc)
    return kept, dropped
