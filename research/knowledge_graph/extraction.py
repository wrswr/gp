"""Conservative announcement-to-event candidate extraction.

This is a research candidate generator, not a sentiment classifier. It keeps
source spans and denominator counts, and never assigns stock direction or weight.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import re
from collections import Counter, defaultdict
from typing import Any, Iterable

from .contracts import ContractError, compute_source_byte_span, document_eligibility, pit_availability, validate_record
from .entity_resolution import find_exact_entity_mentions, find_exact_mentions
from .pdf_extraction import locate_pdf_span, parse_pdf_document


@dataclass(frozen=True)
class EventRule:
    event_type: str
    factor_candidate: str
    pattern: re.Pattern[str]


_RULES = tuple(
    EventRule(event_type, factor_id, re.compile(pattern, re.IGNORECASE))
    for event_type, factor_id, pattern in (
        ("policy_support", "policy_support", r"国家扶持|政策支持|专项资金|财政补贴|税收优惠|政府补助|扶持政策"),
        ("regulatory_action", "regulatory_risk", r"立案调查|监管处罚|行政处罚|监管警示|交易所问询|监管函|纪律处分"),
        ("commercial_contract", "contract_commercialization", r"签订.{0,8}合同|签署.{0,8}协议|中标|达成.{0,8}合作|战略合作|订单金额"),
        ("production_capacity", "capacity_production", r"正式投产|建成投产|产能释放|产能扩建|量产|产线投产|项目落地"),
        ("technology_progress", "technology_progress", r"技术突破|研发成功|取得专利|专利授权|技术成果|通过验证|产品定型"),
        ("supply_demand", "industry_supply_demand", r"供不应求|供应短缺|资源紧缺|库存告急|供给收缩|需求大幅增长"),
        ("price_change", "product_price", r"产品.{0,6}(涨价|提价|降价)|价格.{0,6}(上涨|下调|上调)|调价通知"),
        ("financial_performance", "financial_performance", r"业绩预增|业绩预减|净利润|营业收入|扭亏为盈|亏损扩大|财报"),
        ("capital_action", "capital_action", r"股东增持|股东减持|股份回购|回购股份|质押|解除质押"),
        ("corporate_event", "corporate_event", r"重大重组|资产收购|资产出售|控制权变更|停牌|退市风险警示"),
        ("legal_credit_risk", "legal_credit_risk", r"被执行人|失信被执行|诉讼|仲裁|债务逾期|债务违约|破产重整"),
    )
)
_STATE_RULES = (
    ("corrected", re.compile(r"更正公告|修订公告|补充公告")),
    ("terminated", re.compile(r"终止|取消|解除协议|停止实施")),
    ("implemented", re.compile(r"已投产|正式投产|已完成|正式实施|已交付|项目落地")),
    ("signed", re.compile(r"签署|签订|中标|达成协议|合同生效")),
    ("intention", re.compile(r"拟|计划|意向|筹划|预计将")),
)


def _event_state(text: str, focus_start: int, focus_end: int) -> str:
    """Resolve the explicit lifecycle cue nearest to one event/relation phrase.

    A document sentence can describe several different lifecycle steps (for
    example, a contract being signed and a plant later entering production).
    The old fixed-priority scan applied the first status in the entire context
    to every candidate. Bind cues to the candidate span instead; ties between
    different states remain unknown. A nearby intention marker immediately
    governing the phrase takes precedence over the verb's completed form.
    """
    if (
        not isinstance(text, str)
        or isinstance(focus_start, bool)
        or not isinstance(focus_start, int)
        or isinstance(focus_end, bool)
        or not isinstance(focus_end, int)
        or focus_start < 0
        or focus_end < focus_start
        or focus_end > len(text)
    ):
        return "unknown"

    cues: list[tuple[int, str, int, int]] = []
    for state, pattern in _STATE_RULES:
        for match in pattern.finditer(text):
            if match.end() <= focus_start:
                distance = focus_start - match.end()
            elif match.start() >= focus_end:
                distance = match.start() - focus_end
            else:
                distance = 0
            cues.append((distance, state, match.start(), match.end()))

    if not cues:
        return "announced"

    intention_pattern = _STATE_RULES[-1][1]
    for intention in intention_pattern.finditer(text, max(0, focus_start - 20), focus_start):
        between = text[intention.end():focus_start]
        if len(between) <= 12 and not re.search(r"[。！？；;,，\n]", between):
            return "intention"

    nearest_distance = min(item[0] for item in cues)
    nearest_states = {item[1] for item in cues if item[0] == nearest_distance}
    return next(iter(nearest_states)) if len(nearest_states) == 1 else "unknown"


def _has_correction_marker(text: str) -> bool:
    return _STATE_RULES[0][1].search(text) is not None


_PERCENT_TOKEN = re.compile(
    r"(?P<number>[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*[%％]"
)
_CLAUSE_BREAKS = "。！？；;\n"


def _explicit_price_value(text: str, start: int, end: int, matched_text: str) -> dict[str, Any]:
    """Keep only an unambiguous literal percentage adjacent to a price event.

    A numeric value is accepted only when the source clause contains exactly
    one percentage token and it is local to the matched price phrase. Direction
    here describes the explicitly stated product-price event, never the stock
    forecast direction.
    """
    direction = None
    if re.search(r"涨价|提价|上调|上涨|涨幅", matched_text):
        direction = "up"
    elif re.search(r"降价|下调|下降|降幅", matched_text):
        direction = "down"

    left = max((text.rfind(mark, 0, start) for mark in _CLAUSE_BREAKS), default=-1) + 1
    right_candidates = [text.find(mark, end) for mark in _CLAUSE_BREAKS if text.find(mark, end) >= 0]
    right = min(right_candidates) if right_candidates else len(text)
    tokens = list(_PERCENT_TOKEN.finditer(text, left, right))
    nearby = [token for token in tokens if token.start() - end <= 40 and start - token.end() <= 40]

    numeric_status = "not_present"
    numeric_reason = "explicit_percentage_not_stated"
    value = direction
    unit = None
    value_type = "categorical" if direction else "unknown"
    evidence_refs: list[dict[str, Any]] = []
    for token in tokens:
        evidence_text = token.group(0).strip()
        evidence_refs.append({
            "start_char": token.start(),
            "end_char": token.end(),
            "matched_text": evidence_text,
            "matched_text_sha256": hashlib.sha256(evidence_text.encode("utf-8")).hexdigest(),
        })

    if len(tokens) > 1:
        numeric_status = "ambiguous_multiple_percentages"
        numeric_reason = "source_clause_contains_multiple_percentages"
    elif len(tokens) == 1 and len(nearby) == 1:
        token = tokens[0]
        raw = token.group("number").replace(",", "")
        try:
            parsed = float(raw)
        except (OverflowError, ValueError):
            parsed = math.inf
        explicit_sign = raw.startswith(("+", "-"))
        sign_conflict = explicit_sign and direction in {"up", "down"} and (
            (direction == "up" and parsed < 0) or (direction == "down" and parsed > 0)
        )
        if not math.isfinite(parsed):
            numeric_status = "invalid_numeric_percentage"
            numeric_reason = "percentage_outside_finite_numeric_range"
        elif sign_conflict:
            numeric_status = "direction_conflict"
            numeric_reason = "explicit_numeric_sign_conflicts_with_price_wording"
        else:
            value = parsed
            if direction == "up" and parsed >= 0:
                value = abs(parsed)
            elif direction == "down" and parsed >= 0:
                value = -abs(parsed)
            unit = "percent" if direction else "percent_magnitude"
            value_type = "numeric"
            numeric_status = "captured_source_explicit"
            numeric_reason = ""
    elif tokens:
        numeric_status = "percentage_not_local_to_event"
        numeric_reason = "percentage_not_within_40_characters_of_price_phrase"

    if value is None:
        value_type = "unknown"
    return {
        "value": value,
        "unit": unit,
        "value_type": value_type,
        "value_missing_reason": None if value is not None else "price_direction_and_value_not_stated",
        "evidence_refs": evidence_refs,
        "metadata": {
            "event_value_direction": direction or "unknown",
            "numeric_value_status": numeric_status,
            "numeric_value_missing_reason": numeric_reason or None,
        },
    }


def _instrument_subject(document: dict[str, Any], text: str, instruments: list[dict[str, Any]], anchor_at: str) -> tuple[str | None, list[dict[str, Any]]]:
    metadata = document.get("metadata") if isinstance(document.get("metadata"), dict) else {}
    linked = metadata.get("instrument_id")
    if isinstance(linked, str) and linked:
        matches = [item for item in instruments if str(item.get("instrument_id")) == linked]
        if len(matches) == 1:
            try:
                validate_record("instrument", matches[0])
                available, _ = pit_availability("instrument", matches[0], anchor_at)
            except (ContractError, TypeError):
                available = False
            if available:
                return linked, []
    scan = find_exact_mentions(text, instruments, anchor_at)
    matched = scan.get("matched", [])
    if len(matched) == 1:
        return matched[0]["instrument_id"], []
    unresolved = [{"instrument_id": item["instrument_id"], "matched_aliases": item["matched_aliases"]} for item in matched]
    return None, unresolved


_RELATION_RULES = tuple(
    (predicate, re.compile(pattern, re.IGNORECASE))
    for predicate, pattern in (
        ("cooperation", r"合作|合资|联合开发|共同研发|战略联盟"),
        ("supplier_customer", r"(?:向|从).{0,12}(?:采购|供货)|(?:为|给).{0,12}(?:供货|供应)|(?:供货|供应).{0,8}(?:给|至)|采购自|供销关系"),
        ("ownership_investment", r"收购|控股|参股|投资|子公司|股权"),
        ("product_industry_link", r"主营|产品|产能|原材料|上游|下游|产业链"),
    )
)


def _relation_candidates(
    source_document: dict[str, Any], text: str, entities: list[dict[str, Any]], anchor_at: str,
) -> tuple[list[dict[str, Any]], Counter[str], list[dict[str, Any]]]:
    candidates = []
    excluded: Counter[str] = Counter()
    outcomes: list[dict[str, Any]] = []
    sentence_pattern = re.compile(r"[^。！？；;\n]+[。！？；;\n]?", re.UNICODE)

    def record_outcome(
        predicate: str, match: re.Match[str], sentence_start: int, outcome: str,
        *, reason: str | None = None, candidate_relation_id: str | None = None,
        entity_ids: list[str] | None = None,
    ) -> None:
        outcomes.append({
            "predicate": predicate,
            "start_char": sentence_start + match.start(),
            "end_char": sentence_start + match.end(),
            "matched_text": match.group(0),
            "outcome": outcome,
            "reason": reason,
            "candidate_relation_id": candidate_relation_id,
            "entity_ids": entity_ids or [],
        })

    for sentence_match in sentence_pattern.finditer(text):
        sentence = sentence_match.group(0)
        sentence_start = sentence_match.start()
        relation_matches = [(predicate, match) for predicate, pattern in _RELATION_RULES for match in pattern.finditer(sentence)]
        if not relation_matches:
            continue
        mentions = []
        # Resolve entities on the exact source sentence through the same NFKC
        # and case-fold path used by the public entity scan. Re-searching the
        # raw sentence with normalized aliases missed compatibility forms such
        # as full-width Latin names after they had already been recognized.
        sentence_scan = find_exact_entity_mentions(sentence, entities, anchor_at)
        for row in sentence_scan.get("matches", []):
            mentions.append((row.get("first_position", len(sentence)), row["entity_id"], row.get("entity_type", "company")))
        mentions.sort(key=lambda item: (item[0], item[1]))
        unique = []
        seen = set()
        for item in mentions:
            if item[1] not in seen:
                unique.append(item)
                seen.add(item[1])
        alias_owners: dict[str, set[str]] = defaultdict(set)
        for row in sentence_scan.get("matches", []):
            for alias in row.get("matched_aliases", []):
                alias_owners[alias].add(row["entity_id"])
        ambiguous_alias = any(len(owners) > 1 for owners in alias_owners.values())
        entity_ids = [item[1] for item in unique]
        evidence_text = sentence.strip()
        source_identity_valid = (
            isinstance(source_document.get("doc_id"), str) and bool(source_document["doc_id"].strip())
            and isinstance(source_document.get("source_id"), str) and bool(source_document["source_id"].strip())
            and isinstance(source_document.get("content_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", source_document["content_sha256"]) is not None
        )
        for predicate, match in relation_matches:
            if not source_identity_valid or not evidence_text:
                excluded["relation_evidence_invalid"] += 1
                record_outcome(
                    predicate, match, sentence_start, "invalid_evidence",
                    reason="source_document_identity_invalid" if not source_identity_valid else "empty_evidence_text",
                    entity_ids=entity_ids,
                )
                continue
            if ambiguous_alias or len(unique) > 2:
                excluded["relation_ambiguous_entity_set"] += 1
                if len(unique) != 2:
                    excluded["relation_sentence_entity_count_not_two"] += 1
                record_outcome(
                    predicate, match, sentence_start, "ambiguous_entity_set",
                    reason="alias_collision" if ambiguous_alias else "more_than_two_entities",
                    entity_ids=entity_ids,
                )
                continue
            if len(unique) < 2:
                excluded["relation_sentence_entity_count_not_two"] += 1
                excluded["relation_insufficient_entities"] += 1
                record_outcome(
                    predicate, match, sentence_start, "insufficient_entities",
                    reason="fewer_than_two_entities", entity_ids=entity_ids,
                )
                continue
            left, right = unique
            start, end = sentence_start + match.start(), sentence_start + match.end()
            relation_id = hashlib.sha256(
                f"{source_document['doc_id']}|{source_document['content_sha256']}|{left[1]}|{predicate}|{right[1]}|{start}|{end}".encode("utf-8")
            ).hexdigest()
            duplicate_group_id = hashlib.sha256(
                f"relation|{source_document['content_sha256']}|{left[1]}|{predicate}|{right[1]}|{start}|{end}|{hashlib.sha256(match.group(0).encode('utf-8')).hexdigest()}".encode("utf-8")
            ).hexdigest()
            detected_state = _event_state(evidence_text, match.start(), match.end())
            payload = {
                "schema_version": 1, "revision": 1, "relation_id": relation_id,
                "subject_id": left[1], "predicate": predicate, "object_id": right[1],
                "state": "announced" if detected_state == "corrected" else detected_state, "valid_from": None,
                "published_at": source_document.get("published_at"),
                "first_seen_at": source_document.get("first_seen_at"),
                "time_precision": source_document.get("time_precision", "unknown"),
                "review_status": "candidate",
                "evidence_refs": [{
                    "doc_id": source_document["doc_id"], "source_id": source_document["source_id"],
                    "content_sha256": source_document["content_sha256"],
                    "start_char": sentence_start, "end_char": sentence_start + len(sentence),
                    "matched_text": evidence_text,
                    "matched_text_sha256": hashlib.sha256(evidence_text.encode("utf-8")).hexdigest(),
                }],
                "metadata": {"review_status": "candidate", "validity_status": "unknown", "correction_hint": _has_correction_marker(evidence_text), "duplicate_group_id": duplicate_group_id, "confidence": None, "entity_types": [left[2], right[2]]},
            }
            try:
                from .contracts import validate_record
                validated = validate_record("relation", payload)
                candidates.append(validated)
                record_outcome(
                    predicate, match, sentence_start, "valid_candidate",
                    candidate_relation_id=relation_id, entity_ids=entity_ids,
                )
            except (ContractError, TypeError) as exc:
                excluded["relation_candidate_contract_invalid"] += 1
                record_outcome(
                    predicate, match, sentence_start, "invalid_contract",
                    reason=getattr(exc, "code", "candidate_contract_type_error"), entity_ids=entity_ids,
                )
    return candidates, excluded, outcomes


def _attach_source_byte_locations(
    records: list[dict[str, Any]], *, text: str, content: bytes, encoding: str,
) -> dict[str, int]:
    counts: Counter[str] = Counter()
    for record in records:
        refs = record.get("evidence_refs") if isinstance(record.get("evidence_refs"), list) else []
        for evidence in refs:
            if not isinstance(evidence, dict):
                counts["invalid_evidence_ref"] += 1
                continue
            counts["requested"] += 1
            location, reason = compute_source_byte_span(
                text, content, evidence.get("start_char"), evidence.get("end_char"), encoding,
            )
            if location is None:
                evidence["source_byte_location_status"] = "unknown"
                evidence["source_byte_location_reason"] = reason or "source_byte_span_unavailable"
                counts["unknown"] += 1
                continue
            evidence.update(location)
            evidence["source_byte_location_status"] = "verified"
            counts["verified"] += 1
    return dict(sorted(counts.items()))


def _attach_pdf_page_locations(
    records: list[dict[str, Any]], *, parsed_pdf: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Retain only candidates whose every source span has a verifiable page citation."""
    counts: Counter[str] = Counter()
    retained: list[dict[str, Any]] = []
    for record in records:
        refs = record.get("evidence_refs") if isinstance(record.get("evidence_refs"), list) else []
        locations = []
        valid = bool(refs)
        for evidence in refs:
            counts["page_citation_requested"] += 1
            if not isinstance(evidence, dict):
                valid = False
                counts["invalid_evidence_ref"] += 1
                continue
            location = locate_pdf_span(
                parsed_pdf, evidence.get("start_char"), evidence.get("end_char"),
            )
            if location is None:
                valid = False
                counts["page_citation_unmapped"] += 1
                continue
            locations.append((evidence, location))
        if not valid or len(locations) != len(refs):
            counts["candidate_excluded"] += 1
            continue
        for evidence, location in locations:
            evidence.update(location)
            # PDF container offsets are not text offsets and are never guessed.
            for field in ("source_byte_start", "source_byte_end", "source_byte_encoding"):
                evidence.pop(field, None)
            evidence["source_byte_location_status"] = "unknown"
            evidence["source_byte_location_reason"] = "pdf_container_object_offsets_not_supported"
            counts["page_citation_verified"] += 1
        retained.append(record)
    return retained, dict(sorted(counts.items()))


def extract_event_candidates(
    source_document: dict[str, Any],
    content: bytes,
    *,
    anchor_at: str,
    extractor_version: str,
    instruments: Iterable[dict[str, Any]] = (),
    entities: Iterable[dict[str, Any]] = (),
    purpose: str = "research",
) -> dict[str, Any]:
    """Extract candidate event records from one captured, licensed, PIT document."""
    source_id = source_document.get("doc_id") if isinstance(source_document, dict) else None
    result: dict[str, Any] = {
        "status": "held", "doc_id": source_id, "requested": 1,
        "eligible": 0, "excluded": {}, "content_sha256": None,
        "event_candidates": [], "relation_candidates": [], "factor_candidates": [], "candidate_count": 0,
        "relation_rule_matches_requested": 0, "relation_match_outcomes": [],
        "relation_match_outcome_counts": {},
    }
    if not isinstance(content, bytes):
        result["excluded"] = {"content_not_bytes": 1}
        return result
    content_hash = hashlib.sha256(content).hexdigest()
    result["content_sha256"] = content_hash
    try:
        source_document = validate_record("source_document", source_document)
    except (ContractError, TypeError):
        result["excluded"] = {"source_document_contract_invalid": 1}
        return result
    if source_document.get("content_sha256") != content_hash:
        result["excluded"] = {"content_hash_mismatch": 1}
        return result
    eligible, reason = document_eligibility(source_document, anchor_at, purpose)
    if not eligible:
        result["excluded"] = {reason: 1}
        return result
    metadata = source_document.get("metadata") if isinstance(source_document.get("metadata"), dict) else {}
    declared_encoding = metadata.get("encoding")
    is_pdf = b"%PDF-" in content[:1024]
    parsed_pdf = None
    if is_pdf:
        parsed_pdf = parse_pdf_document(content)
        if parsed_pdf.get("status") not in {"complete", "partial"} or not isinstance(parsed_pdf.get("text"), str):
            reason_code = parsed_pdf.get("reason") or "pdf_text_unavailable"
            result["excluded"] = {reason_code: 1}
            result["pdf_extraction"] = {
                key: parsed_pdf.get(key) for key in (
                    "status", "reason", "parser_id", "parser_version", "extraction_version",
                    "requested_pages", "text_pages", "no_text_pages", "failed_pages",
                )
            }
            return result
        text = parsed_pdf["text"]
    else:
        try:
            if declared_encoding is None:
                text = content.decode("utf-8", errors="strict")
            elif isinstance(declared_encoding, str) and declared_encoding.lower() in {"utf-8", "utf8", "gb18030", "gbk"}:
                text = content.decode(declared_encoding, errors="strict")
            else:
                result["excluded"] = {"unsupported_declared_encoding": 1}
                return result
        except (UnicodeDecodeError, LookupError, AttributeError):
            result["excluded"] = {"declared_encoding_decode_failed" if declared_encoding else "content_not_utf8" : 1}
            return result
    if not isinstance(extractor_version, str) or not extractor_version.strip():
        result["excluded"] = {"extractor_version_missing": 1}
        return result

    result["eligible"] = 1
    catalog = list(instruments)
    subject_id, unresolved = _instrument_subject(source_document, text, catalog, anchor_at)
    found: dict[tuple[str, int, int], tuple[EventRule, re.Match[str]]] = {}
    for rule in _RULES:
        for match in rule.pattern.finditer(text):
            found.setdefault((rule.event_type, match.start(), match.end()), (rule, match))
    events = []
    factor_candidates: dict[str, dict[str, Any]] = {}
    published_at = source_document.get("published_at")
    first_seen_at = source_document.get("first_seen_at")
    time_precision = source_document.get("time_precision", "unknown")
    for (event_type, start, end), (rule, match) in sorted(found.items(), key=lambda item: (item[0][1], item[0][0], item[0][2])):
        phrase = match.group(0)
        evidence = {
            "doc_id": source_document["doc_id"], "source_id": source_document["source_id"],
            "content_sha256": content_hash, "start_char": start, "end_char": end,
            "matched_text": phrase, "matched_text_sha256": hashlib.sha256(phrase.encode("utf-8")).hexdigest(),
        }
        event_id = hashlib.sha256(f"{source_document['doc_id']}|{content_hash}|{event_type}|{start}|{end}".encode("utf-8")).hexdigest()
        duplicate_group_id = hashlib.sha256(
            f"event|{content_hash}|{extractor_version}|{subject_id or 'unknown'}|{event_type}|{start}|{end}|{hashlib.sha256(phrase.encode('utf-8')).hexdigest()}".encode("utf-8")
        ).hexdigest()
        context_start = max(0, start - 80)
        local_context = text[context_start:min(len(text), end + 80)]
        detected_state = _event_state(local_context, start - context_start, end - context_start)
        value_fields = (
            _explicit_price_value(text, start, end, phrase)
            if event_type == "price_change"
            else {
                "value": None,
                "unit": None,
                "value_type": "not_stated",
                "value_missing_reason": "candidate_extractor_does_not_infer_numeric_effect",
                "evidence_refs": [],
                "metadata": {},
            }
        )
        event = {
            "schema_version": 1, "revision": 1, "event_id": event_id,
            "event_type": event_type, "state": "announced" if detected_state == "corrected" else detected_state,
            "subject_id": subject_id, "occurred_at": None, "occurred_missing_reason": "not_stated_in_source",
            "published_at": published_at, "first_seen_at": first_seen_at,
            "time_precision": time_precision, "value": value_fields["value"], "unit": value_fields["unit"],
            "value_type": value_fields["value_type"], "value_missing_reason": value_fields["value_missing_reason"],
            "evidence_refs": [
                evidence,
                *[
                    {
                        "doc_id": source_document["doc_id"],
                        "source_id": source_document["source_id"],
                        "content_sha256": content_hash,
                        **value_ref,
                    }
                    for value_ref in value_fields["evidence_refs"]
                ],
            ],
            "extractor_version": extractor_version,
            "review_status": "candidate", "unresolved_entities": unresolved,
            "metadata": {
                "factor_candidate_id": rule.factor_candidate, "duplicate_group_id": duplicate_group_id,
                "direction": "unknown", "weight": None,
                "correction_hint": _has_correction_marker(local_context), **value_fields["metadata"],
            },
        }
        # Invalid/insufficient publication clocks remain explicit held candidates,
        # rather than being made eligible by assigning a guessed timestamp.
        try:
            event = validate_record("event", event)
        except (ValueError, TypeError):
            result["excluded"]["candidate_contract_invalid"] = result["excluded"].get("candidate_contract_invalid", 0) + 1
            continue
        events.append(event)
        factor_candidates[rule.factor_candidate] = {
            "factor_candidate_id": rule.factor_candidate,
            "status": "candidate_unvalidated", "event_type": event_type,
            "source_event_ids": sorted(set(factor_candidates.get(rule.factor_candidate, {}).get("source_event_ids", []) + [event_id])),
            "direction": "unknown", "weight": None,
        }
    entity_catalog = catalog + list(entities)
    relation_candidates, relation_excluded, relation_match_outcomes = _relation_candidates(
        source_document, text, entity_catalog, anchor_at,
    )
    if parsed_pdf is not None:
        all_records, pdf_page_citation_counts = _attach_pdf_page_locations(
            events + relation_candidates, parsed_pdf=parsed_pdf,
        )
        retained_ids = {id(record) for record in all_records}
        events = [record for record in events if id(record) in retained_ids]
        relation_candidates = [record for record in relation_candidates if id(record) in retained_ids]
        retained_relation_ids = {record.get("relation_id") for record in relation_candidates}
        for outcome in relation_match_outcomes:
            if (outcome["outcome"] == "valid_candidate"
                    and outcome.get("candidate_relation_id") not in retained_relation_ids):
                outcome["outcome"] = "invalid_evidence"
                outcome["reason"] = "pdf_page_citation_unavailable"
                relation_excluded["relation_pdf_page_citation_unavailable"] += 1
        retained_event_ids = {record.get("event_id") for record in events}
        factor_candidates = {
            factor_id: {
                **candidate,
                "source_event_ids": [
                    event_id for event_id in candidate.get("source_event_ids", [])
                    if event_id in retained_event_ids
                ],
            }
            for factor_id, candidate in factor_candidates.items()
            if any(event_id in retained_event_ids for event_id in candidate.get("source_event_ids", []))
        }
        rejected = pdf_page_citation_counts.get("candidate_excluded", 0)
        if rejected:
            result["excluded"]["pdf_page_citation_unavailable"] = rejected
        byte_location_counts = {
            "requested": pdf_page_citation_counts.get("page_citation_requested", 0),
            "unknown": pdf_page_citation_counts.get("page_citation_requested", 0),
        }
    else:
        pdf_page_citation_counts = None
        byte_location_counts = _attach_source_byte_locations(
            events + relation_candidates, text=text, content=content,
            encoding=declared_encoding or "utf-8",
        )
    result["excluded"].update({f"relation_{key}": value for key, value in relation_excluded.items()})
    result.update({
        "status": "partial" if parsed_pdf is not None and parsed_pdf.get("status") == "partial" else "complete",
        "event_candidates": events,
        "relation_candidates": relation_candidates,
        "source_byte_locations": byte_location_counts,
        "factor_candidates": [factor_candidates[key] for key in sorted(factor_candidates)],
        "candidate_count": len(events),
        "factor_candidate_count": len(factor_candidates),
        "relation_rule_matches_requested": len(relation_match_outcomes),
        "relation_match_outcomes": relation_match_outcomes,
        "relation_match_outcome_counts": dict(sorted(Counter(
            row["outcome"] for row in relation_match_outcomes
        ).items())),
        "instrument_scan": find_exact_mentions(text, catalog, anchor_at),
        "entity_scan": find_exact_entity_mentions(text, entity_catalog, anchor_at),
    })
    if parsed_pdf is not None:
        result["pdf_extraction"] = {
            key: parsed_pdf.get(key) for key in (
                "status", "reason", "parser_id", "parser_version", "extraction_version",
                "requested_pages", "text_pages", "no_text_pages", "failed_pages",
            )
        }
        result["pdf_page_map"] = parsed_pdf["page_map"]
        result["pdf_page_citations"] = pdf_page_citation_counts
    result["excluded"] = dict(sorted(result["excluded"].items()))
    return result


def extract_batch(documents: Iterable[dict[str, Any]], *, anchor_at: str, extractor_version: str, instruments: Iterable[dict[str, Any]] = (), entities: Iterable[dict[str, Any]] = ()) -> dict[str, Any]:
    """Process explicit requests while preserving success, failure and held counts."""
    catalog = list(instruments)
    entity_catalog = list(entities)
    rows = []
    exclusions: Counter[str] = Counter()
    totals = Counter()
    relation_outcome_counts: Counter[str] = Counter()
    for item in documents:
        totals["requested"] += 1
        if not isinstance(item, dict):
            row = {
                "status": "held", "requested": 1, "eligible": 0, "candidate_count": 0,
                "relation_candidates": [], "relation_rule_matches_requested": 0,
                "relation_match_outcomes": [], "relation_match_outcome_counts": {},
                "excluded": {"request_not_object": 1},
            }
        else:
            row = extract_event_candidates(
                item.get("source_document", {}), item.get("content"),
                anchor_at=anchor_at, extractor_version=extractor_version,
                instruments=catalog, entities=entity_catalog, purpose=item.get("purpose", "research"),
            )
        rows.append(row)
        totals["eligible"] += row["eligible"]
        totals["candidate_events"] += row["candidate_count"]
        totals["candidate_relations"] += len(row.get("relation_candidates", []))
        totals["relation_rule_matches_requested"] += row.get("relation_rule_matches_requested", 0)
        relation_outcome_counts.update(row.get("relation_match_outcome_counts", {}))
        totals["failed_or_held"] += int(row["status"] != "complete")
        exclusions.update(row.get("excluded", {}))
    group_members: dict[tuple[str, str], list[dict[str, Any]]] = {}
    candidate_records = 0
    unidentified_records = 0
    for document_result in rows:
        if not isinstance(document_result, dict):
            continue
        source_doc_id = document_result.get("doc_id")
        for record_type, field in (("event", "event_candidates"), ("relation", "relation_candidates")):
            records = document_result.get(field, [])
            if not isinstance(records, list):
                continue
            for record in records:
                candidate_records += 1
                metadata = record.get("metadata") if isinstance(record, dict) and isinstance(record.get("metadata"), dict) else {}
                group_id = metadata.get("duplicate_group_id")
                if not isinstance(group_id, str) or not re.fullmatch(r"[0-9a-f]{64}", group_id):
                    unidentified_records += 1
                    continue
                evidence_refs = record.get("evidence_refs", [])
                primary_ref = evidence_refs[0] if isinstance(evidence_refs, list) and evidence_refs and isinstance(evidence_refs[0], dict) else {}
                member = {
                    "record_id": record.get("event_id", record.get("relation_id")),
                    "source_doc_id": primary_ref.get("doc_id", source_doc_id),
                    "source_id": primary_ref.get("source_id"),
                    "content_sha256": primary_ref.get("content_sha256"),
                }
                group_members.setdefault((record_type, group_id), []).append(member)
    duplicate_groups = []
    duplicate_records = sum(max(0, len(members) - 1) for members in group_members.values())
    for (record_type, group_id), members in sorted(group_members.items()):
        source_refs: dict[tuple[Any, ...], dict[str, Any]] = {}
        for member in members:
            identity = tuple(member.get(key) for key in ("source_doc_id", "source_id", "content_sha256"))
            source_refs.setdefault(identity, member)
        unique_sources = sorted(source_refs.values(), key=lambda item: (str(item.get("source_id") or ""), str(item.get("source_doc_id") or ""), str(item.get("record_id") or "")))
        duplicate_count = max(0, len(members) - 1)
        if duplicate_count:
            duplicate_groups.append({
                "record_type": record_type, "duplicate_group_id": group_id,
                "member_count": len(unique_sources), "candidate_occurrences": len(members),
                "duplicate_records": duplicate_count, "sources": unique_sources,
            })
    unique_group_count = len(group_members)
    return {
        "status": "complete", "anchor_at": anchor_at, "extractor_version": extractor_version,
        "requested": totals["requested"], "eligible": totals["eligible"],
        "failed_or_held": totals["failed_or_held"], "candidate_events": totals["candidate_events"],
        "candidate_relations": totals["candidate_relations"],
        "relation_rule_matches_requested": totals["relation_rule_matches_requested"],
        "relation_match_outcome_counts": dict(sorted(relation_outcome_counts.items())),
        "duplicate_summary": {
            "candidate_records": candidate_records,
            "unique_group_count": unique_group_count,
            "duplicate_records": duplicate_records,
            "unidentified_records": unidentified_records,
            "groups": duplicate_groups,
        },
        "excluded": dict(sorted(exclusions.items())), "documents": rows,
    }
