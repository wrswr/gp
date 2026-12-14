"""Source/dataset/purpose-specific W0 market-data access gate.

This module reads a local, non-secret JSON rights registry and an optional
project-owner access confirmation. Documented mode validates provider evidence;
owner-confirmed mode permits selected registered read/cache/display scopes.
Neither mode performs
network I/O and does not infer data rights from transport reachability or a
client-library license. Existing fetch paths must explicitly call
``require_source_rights`` before they read, cache, persist, research, or display
market data; this module is not a global network interceptor. A narrow,
owner-directed development-page policy permits daily OHLCV display while
keeping provider and commercial rights unasserted.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping


REGISTRY_VERSION = "w0-source-rights-registry-v1"
VALID_PURPOSES = frozenset(
    {"display_history", "current_review", "historical_research", "prospective_validation"}
)
VALID_RIGHTS = frozenset({"approved", "denied", "pending_written_evidence"})
VALID_PERMISSION_STATES = frozenset({"allowed", "denied", "unconfirmed"})
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parents[1] / "config" / "source_rights_registry.json"

# Built-in requirements cannot be removed by registry configuration. Caller
# operations may add more checks (e.g. model_training or raw_redistribution).
PURPOSE_OPERATIONS = {
    "display_history": ("data_access", "local_storage", "derived_output_display"),
    "current_review": (
        "data_access", "local_storage", "current_review", "derived_output_display"
    ),
    "historical_research": ("data_access", "local_storage", "offline_research"),
    "prospective_validation": (
        "data_access", "local_storage", "prospective_validation"
    ),
}

REASON_MESSAGES = {
    "SOURCE_ACCESS_CONFIG_INVALID": "数据源访问配置损坏或无效，请在后台配置重新保存。",
    "SOURCE_ACCESS_NOT_CONFIRMED": "项目负责人尚未确认该来源或该用途。",
    "SOURCE_ACCESS_ENVIRONMENT_MISMATCH": "负责人确认的运行环境与当前项目环境不一致。",
    "SOURCE_RIGHTS_PURPOSE_INVALID": "请求用途不在 W0 允许枚举内。",
    "SOURCE_RIGHTS_REQUEST_TIME_INVALID": "裁决时间必须带明确时区。",
    "SOURCE_RIGHTS_FREQUENCY_UNKNOWN": "该来源未登记请求的数据频率。",
    "SOURCE_RIGHTS_FREQUENCY_REQUIRED": "该数据集请求必须明确数据频率。",
    "SOURCE_RIGHTS_REGISTRY_MISSING": "数据源权利登记簿不存在；按默认策略阻止。",
    "SOURCE_RIGHTS_REGISTRY_INVALID": "数据源权利登记簿无效；按默认策略阻止。",
    "SOURCE_RIGHTS_LICENSEE_UNSET": "项目被许可主体尚未确认；按默认策略阻止。",
    "SOURCE_RIGHTS_SOURCE_UNKNOWN": "该数据源没有登记；未知来源默认待书面证明。",
    "SOURCE_RIGHTS_CONTRACT_VERSION_UNKNOWN": "上游/API 数据合同版本未知，不能升级准入。",
    "SOURCE_RIGHTS_CONTRACT_VERSION_MISMATCH": "请求使用的上游/API 数据合同版本与授权登记不一致。",
    "SOURCE_RIGHTS_TERMS_VERSION_UNKNOWN": "许可条款版本未知，不能升级准入。",
    "SOURCE_RIGHTS_DATASET_UNKNOWN": "该来源未登记此数据集/频率。",
    "SOURCE_RIGHTS_PURPOSE_UNREGISTERED": "该来源未登记此用途；不得从其他用途推定授权。",
    "SOURCE_RIGHTS_DENIED": "登记状态明确禁止此用途。",
    "SOURCE_RIGHTS_PENDING": "此来源/数据集/用途尚无明确批准的书面权利证据。",
    "SOURCE_RIGHTS_PERMISSION_DENIED": "请求所需的数据处理权限被明确拒绝。",
    "SOURCE_RIGHTS_PERMISSION_UNCONFIRMED": "请求所需的数据处理权限未获明确书面确认。",
    "SOURCE_RIGHTS_EVIDENCE_MISSING": "批准记录缺少可审计的书面证据字段。",
    "SOURCE_RIGHTS_EVIDENCE_INVALID": "批准记录的书面证据元数据不完整或格式无效。",
    "SOURCE_RIGHTS_EVIDENCE_SCOPE_MISMATCH": "书面证据范围未覆盖当前主体、来源、产品、频率、用途或环境。",
    "SOURCE_RIGHTS_TERMS_VERSION_MISMATCH": "权利登记簿中的许可条款版本或文件摘要与书面证据不一致。",
    "SOURCE_RIGHTS_NOT_YET_EFFECTIVE": "许可尚未生效。",
    "SOURCE_RIGHTS_EXPIRED": "许可已到期。",
    "SOURCE_RIGHTS_RETENTION_EXPIRED": "本地留存期限已到期。",
    "SOURCE_RIGHTS_OPERATION_INVALID": "附加请求权限名称无效。",
    "SOURCE_ACCESS_DEVELOPMENT_DISPLAY": (
        "项目负责人已允许开发环境展示本地日线数据；此状态不表示供应商书面授权、商业使用或外部分发权利。"
    ),
}


def _development_display_scope_allowed(
    registry: Mapping[str, Any], access: Mapping[str, Any], *,
    source_id: str, dataset: str, frequency: str | None, purpose: str,
    operations: Iterable[str], use: str | None,
) -> bool:
    """Allow the owner's narrow dev-page display scope without claiming provider rights.

    This is deliberately limited to daily OHLCV in the development UI. It does
    not permit model training, formal research/validation, or redistribution,
    and any explicit source/purpose/operation denial still wins.
    """
    policy = registry.get("development_display_policy")
    context = registry.get("project_context")
    if not isinstance(policy, dict) or not isinstance(context, dict):
        return False
    if (policy.get("enabled") is not True
            or policy.get("environment") != "development"
            or context.get("environment") != "development"
            or access.get("mode") != "documented"):
        return False
    sources = policy.get("sources")
    datasets = policy.get("datasets")
    frequencies = policy.get("frequencies")
    purposes = policy.get("purposes")
    uses = policy.get("uses")
    allowed_operations = policy.get("operations")
    if not all(isinstance(items, list) for items in
               (sources, datasets, frequencies, purposes, uses, allowed_operations)):
        return False
    if (source_id not in sources or dataset not in datasets
            or frequency not in frequencies or purpose not in purposes
            or use not in uses):
        return False
    required_operations = set(PURPOSE_OPERATIONS.get(purpose, ())) | set(operations)
    if not required_operations <= set(allowed_operations):
        return False

    # Local files are already inside the owner's machine and are separately
    # listed in the explicit policy. Provider sources must exist in the
    # registry and be pending; an approved scope follows normal evidence checks.
    if source_id == "ohlcv_local_files":
        return True
    source = (registry.get("sources") or {}).get(source_id)
    if not isinstance(source, dict):
        return False
    source_status = source.get("rights_status", "pending_written_evidence")
    if source_status == "denied":
        return False
    if source_status != "pending_written_evidence":
        return False
    try:
        scope = source["datasets"][dataset]["frequencies"][frequency]["purposes"][purpose]
    except (KeyError, TypeError):
        return False
    if not isinstance(scope, dict):
        return False
    purpose_status = scope.get("rights_status", "pending_written_evidence")
    if purpose_status == "denied" or purpose_status != "pending_written_evidence":
        return False
    permissions = scope.get("permissions")
    if not isinstance(permissions, dict):
        return False
    if any(permissions.get(operation) == "denied" for operation in required_operations):
        return False
    if any(permissions.get(operation, "unconfirmed") not in VALID_PERMISSION_STATES
           for operation in required_operations):
        return False
    return True


@dataclass(frozen=True)
class RightsDecision:
    allowed: bool
    reason_code: str
    source_id: str
    dataset: str
    frequency: str | None
    purpose: str
    checked_at: str
    evidence_ref: str | None = None


class SourceRightsBlocked(PermissionError):
    """Stable, readable denial raised by ``require_source_rights``."""

    def __init__(self, decision: RightsDecision):
        self.decision = decision
        self.reason_code = decision.reason_code
        self.source_id = decision.source_id
        self.dataset = decision.dataset
        self.frequency = decision.frequency
        self.purpose = decision.purpose
        message = REASON_MESSAGES.get(decision.reason_code, "数据源权利准入被阻止。")
        super().__init__(
            f"{decision.reason_code}: {message} "
            f"(source={decision.source_id}, dataset={decision.dataset}, "
            f"frequency={decision.frequency or 'unspecified'}, purpose={decision.purpose})"
        )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing {field}")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include timezone")
    return parsed.astimezone(timezone.utc)


def _decision(
    *, allowed: bool, code: str, source_id: str, dataset: str,
    frequency: str | None, purpose: str, checked_at: datetime,
    evidence_ref: str | None = None,
) -> RightsDecision:
    return RightsDecision(
        allowed=allowed,
        reason_code=code,
        source_id=source_id,
        dataset=dataset,
        frequency=frequency,
        purpose=purpose,
        checked_at=checked_at.astimezone(timezone.utc).isoformat(),
        evidence_ref=evidence_ref,
    )


def _load_registry(path: Path) -> Mapping[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SourceRightsBlocked(
            RightsDecision(False, "SOURCE_RIGHTS_REGISTRY_MISSING", "unknown", "unknown", None,
                           "unknown", _utc_now().isoformat())
        ) from exc
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SourceRightsBlocked(
            RightsDecision(False, "SOURCE_RIGHTS_REGISTRY_INVALID", "unknown", "unknown", None,
                           "unknown", _utc_now().isoformat())
        ) from exc
    if not isinstance(raw, dict) or raw.get("registry_version") != REGISTRY_VERSION:
        raise SourceRightsBlocked(
            RightsDecision(False, "SOURCE_RIGHTS_REGISTRY_INVALID", "unknown", "unknown", None,
                           "unknown", _utc_now().isoformat())
        )
    if raw.get("default_rights_status") != "pending_written_evidence":
        # The default is a hard policy constant, not an operator-tunable allow.
        raise SourceRightsBlocked(
            RightsDecision(False, "SOURCE_RIGHTS_REGISTRY_INVALID", "unknown", "unknown", None,
                           "unknown", _utc_now().isoformat())
        )
    if not isinstance(raw.get("sources"), dict) or not isinstance(raw.get("project_context"), dict):
        raise SourceRightsBlocked(
            RightsDecision(False, "SOURCE_RIGHTS_REGISTRY_INVALID", "unknown", "unknown", None,
                           "unknown", _utc_now().isoformat())
        )
    return raw


def _scope_matches(
    evidence: Mapping[str, Any], *, source_id: str, dataset: str,
    frequency: str | None, purpose: str, licensee: str, environment: str,
    product_id: str, source_contract_version: str,
) -> bool:
    frequencies = evidence.get("frequencies")
    environments = evidence.get("environments")
    return (
        evidence.get("source_id") == source_id
        and evidence.get("dataset") == dataset
        and evidence.get("purpose") == purpose
        and evidence.get("licensee_subject") == licensee
        and evidence.get("product_id") == product_id
        and evidence.get("source_contract_version") == source_contract_version
        and isinstance(frequencies, list)
        and (frequency is None or frequency in frequencies)
        and isinstance(environments, list)
        and environment in environments
    )


def _validate_evidence(evidence: Any) -> tuple[bool, str | None]:
    if not isinstance(evidence, dict):
        return False, None
    required = (
        "evidence_type", "evidence_ref", "evidence_sha256", "terms_document_sha256",
        "terms_version",
        "verified_by", "verified_at", "effective_from", "effective_to",
        "source_id", "product_id", "source_contract_version", "dataset", "purpose",
        "licensee_subject",
        "frequencies", "environments",
    )
    if any(not isinstance(evidence.get(key), str) or not evidence.get(key).strip()
           for key in required if key not in {"frequencies", "environments"}):
        return False, None
    if evidence.get("evidence_type") not in {
        "signed_contract", "provider_written_confirmation", "exchange_license", "licensed_data_package"
    }:
        return False, None
    if (not SHA256_RE.fullmatch(evidence.get("evidence_sha256", ""))
            or not SHA256_RE.fullmatch(evidence.get("terms_document_sha256", ""))):
        return False, None
    if not isinstance(evidence.get("frequencies"), list) or not evidence["frequencies"]:
        return False, None
    if not isinstance(evidence.get("environments"), list) or not evidence["environments"]:
        return False, None
    try:
        _as_aware_datetime(evidence.get("verified_at"), "verified_at")
        _as_aware_datetime(evidence.get("effective_from"), "effective_from")
        _as_aware_datetime(evidence.get("effective_to"), "effective_to")
        if "retention_until" in evidence and evidence["retention_until"] is not None:
            _as_aware_datetime(evidence["retention_until"], "retention_until")
    except (TypeError, ValueError):
        return False, None
    return True, evidence.get("evidence_ref")


def check_source_rights(
    source_id: str,
    dataset: str,
    purpose: str,
    *,
    frequency: str | None = None,
    requested_source_contract_version: str | None = None,
    operations: Iterable[str] = (),
    development_use: str | None = None,
    at: datetime | None = None,
    registry_path: str | Path | None = None,
    access_policy_path: str | Path | None = None,
) -> RightsDecision:
    """Evaluate one exact source × dataset × frequency × purpose request.

    ``operations`` can add permission checks but cannot remove requirements
    built into the purpose. No network, credential, SDK license or connectivity
    state is consulted. Missing/malformed entries fail closed, except for the
    explicitly allowlisted default-runtime development display scope.

    ``registry_path`` and ``at`` are trusted internal offline/replay inputs.
    Online integration must use the controlled default registry and current
    time (omit both arguments); never forward external request parameters here.
    """
    checked_at = at if at is not None else _utc_now()
    request_time_valid = (
        isinstance(checked_at, datetime)
        and checked_at.tzinfo is not None
        and checked_at.utcoffset() is not None
    )
    if not request_time_valid:
        # Keep the diagnostic timestamp valid without interpreting a naive
        # caller value in the machine's local timezone.
        checked_at = _utc_now()
    source_key = str(source_id or "").strip().lower()
    dataset_key = str(dataset or "").strip().lower()
    purpose_key = str(purpose or "").strip().lower()
    frequency_key = str(frequency or "").strip().lower() or None

    def result(code: str, evidence_ref: str | None = None) -> RightsDecision:
        return _decision(allowed=False, code=code, source_id=source_key or "unknown",
                         dataset=dataset_key or "unknown", frequency=frequency_key,
                         purpose=purpose_key or "unknown", checked_at=checked_at,
                         evidence_ref=evidence_ref)

    if not request_time_valid:
        return result("SOURCE_RIGHTS_REQUEST_TIME_INVALID")
    if purpose_key not in VALID_PURPOSES:
        return result("SOURCE_RIGHTS_PURPOSE_INVALID")
    if dataset_key == "ohlcv" and not frequency_key:
        return result("SOURCE_RIGHTS_FREQUENCY_REQUIRED")
    try:
        extra_ops = tuple(str(op).strip().lower() for op in operations)
    except TypeError:
        return result("SOURCE_RIGHTS_OPERATION_INVALID")
    if any(not op or not re.fullmatch(r"[a-z][a-z0-9_]*", op) for op in extra_ops):
        return result("SOURCE_RIGHTS_OPERATION_INVALID")

    path = Path(registry_path) if registry_path is not None else DEFAULT_REGISTRY_PATH
    try:
        registry = _load_registry(path)
    except SourceRightsBlocked as exc:
        return result(exc.reason_code)

    context = registry.get("project_context", {})
    # Runtime owner confirmation is a separate access policy, not fabricated
    # provider evidence. Explicit offline registry replays stay self-contained.
    from data_store.source_access_settings import (
        load_access_settings, OWNER_OPERATIONS,
    )
    access = (load_access_settings(path=access_policy_path)
              if access_policy_path is not None else
              load_access_settings() if registry_path is None else {"mode": "documented"})
    if access["mode"] == "invalid":
        return result("SOURCE_ACCESS_CONFIG_INVALID")
    if (registry_path is None and access_policy_path is None
            and _development_display_scope_allowed(
                registry, access, source_id=source_key, dataset=dataset_key,
                frequency=frequency_key, purpose=purpose_key, operations=extra_ops,
                use=development_use,
            )):
        return _decision(
            allowed=True, code="SOURCE_ACCESS_DEVELOPMENT_DISPLAY",
            source_id=source_key, dataset=dataset_key, frequency=frequency_key,
            purpose=purpose_key, checked_at=checked_at,
            evidence_ref=str(registry["development_display_policy"].get("policy_id") or "owner-development-policy"),
        )
    if access["mode"] == "owner_confirmed":
        source = registry["sources"].get(source_key)
        if not isinstance(source, dict):
            return result("SOURCE_RIGHTS_SOURCE_UNKNOWN")
        if source.get("rights_status") not in VALID_RIGHTS:
            return result("SOURCE_RIGHTS_REGISTRY_INVALID")
        if source.get("rights_status") == "denied":
            return result("SOURCE_RIGHTS_DENIED")
        try:
            dataset_entry = source["datasets"][dataset_key]
            scope = dataset_entry["frequencies"][frequency_key] if frequency_key else dataset_entry["purposes"]
            permission = scope["purposes"][purpose_key]
        except (KeyError, TypeError):
            return result("SOURCE_RIGHTS_PURPOSE_UNREGISTERED")
        if not isinstance(permission, dict):
            return result("SOURCE_RIGHTS_PURPOSE_UNREGISTERED")
        if permission.get("rights_status") not in VALID_RIGHTS:
            return result("SOURCE_RIGHTS_REGISTRY_INVALID")
        if permission.get("rights_status") == "denied":
            return result("SOURCE_RIGHTS_DENIED")
        requested_ops = set(PURPOSE_OPERATIONS[purpose_key]) | set(extra_ops)
        permissions = permission.get("permissions", {})
        if not isinstance(permissions, dict):
            return result("SOURCE_RIGHTS_EVIDENCE_INVALID")
        if any(permissions.get(op, "unconfirmed") not in VALID_PERMISSION_STATES for op in requested_ops):
            return result("SOURCE_RIGHTS_REGISTRY_INVALID")
        if any(permissions.get(op) == "denied" for op in requested_ops):
            return result("SOURCE_RIGHTS_PERMISSION_DENIED")
        # Previously documented approvals still undergo expiry/evidence checks.
        if permission.get("rights_status") == "pending_written_evidence":
            if (source_key not in access["confirmed_sources"]
                    or purpose_key not in access.get("purposes", ())
                    or not requested_ops <= OWNER_OPERATIONS):
                return result("SOURCE_ACCESS_NOT_CONFIRMED")
            if access["environment"] != context.get("environment"):
                return result("SOURCE_ACCESS_ENVIRONMENT_MISMATCH")
            contract = source.get("source_contract_version")
            if (contract not in (None, "", "unknown") and requested_source_contract_version is not None
                    and str(requested_source_contract_version).strip() != contract):
                return result("SOURCE_RIGHTS_CONTRACT_VERSION_MISMATCH")
            if _as_aware_datetime(access["confirmed_at"], "confirmed_at") > checked_at:
                return result("SOURCE_RIGHTS_NOT_YET_EFFECTIVE")
            return _decision(
                allowed=True, code="SOURCE_ACCESS_OWNER_CONFIRMED", source_id=source_key,
                dataset=dataset_key, frequency=frequency_key, purpose=purpose_key,
                checked_at=checked_at, evidence_ref="owner-confirmation:" + access["confirmation_id"],
            )
    licensee = context.get("licensee_subject")
    environment = context.get("environment")
    if not isinstance(licensee, str) or not licensee.strip():
        return result("SOURCE_RIGHTS_LICENSEE_UNSET")
    if not isinstance(environment, str) or not environment.strip():
        return result("SOURCE_RIGHTS_REGISTRY_INVALID")

    source = registry["sources"].get(source_key)
    if not isinstance(source, dict):
        return result("SOURCE_RIGHTS_SOURCE_UNKNOWN")
    rights_status = source.get("rights_status", "pending_written_evidence")
    if rights_status == "denied":
        return result("SOURCE_RIGHTS_DENIED")
    if rights_status != "approved":
        return result("SOURCE_RIGHTS_PENDING")

    try:
        if frequency_key:
            frequencies = source["datasets"][dataset_key]["frequencies"]
            if frequency_key not in frequencies:
                return result("SOURCE_RIGHTS_FREQUENCY_UNKNOWN")
            scope = frequencies[frequency_key]
        else:
            scope = source["datasets"][dataset_key]["purposes"]
        permission = scope["purposes"][purpose_key]
    except (KeyError, TypeError):
        # Unknown source/dataset/frequency/purpose never inherits broader scope.
        datasets = source.get("datasets", {})
        if not isinstance(datasets, dict) or dataset_key not in datasets:
            return result("SOURCE_RIGHTS_DATASET_UNKNOWN")
        return result("SOURCE_RIGHTS_PURPOSE_UNREGISTERED")
    if not isinstance(permission, dict):
        return result("SOURCE_RIGHTS_PURPOSE_UNREGISTERED")

    # Explicit purpose denial/pending takes precedence over absent terms.
    purpose_status = permission.get("rights_status", "pending_written_evidence")
    if purpose_status == "denied":
        return result("SOURCE_RIGHTS_DENIED")
    if purpose_status != "approved":
        return result("SOURCE_RIGHTS_PENDING")

    # Contract/API version and legal terms version are different dimensions.
    # The registry's scope entry is the expected legal-terms identity; evidence
    # must match it exactly and may not inherit from source_contract_version.
    terms_version = permission.get("terms_version")
    terms_document_sha256 = permission.get("terms_document_sha256")
    if (not isinstance(terms_version, str) or not terms_version.strip()
            or terms_version.strip().lower() == "unknown"
            or not isinstance(terms_document_sha256, str)
            or not SHA256_RE.fullmatch(terms_document_sha256)):
        return result("SOURCE_RIGHTS_TERMS_VERSION_UNKNOWN")

    product_id = source.get("product_id")
    if not isinstance(product_id, str) or not product_id.strip():
        return result("SOURCE_RIGHTS_EVIDENCE_INVALID")
    source_contract_version = source.get("source_contract_version")
    if (not isinstance(source_contract_version, str)
            or not source_contract_version.strip()
            or source_contract_version.strip().lower() == "unknown"):
        return result("SOURCE_RIGHTS_CONTRACT_VERSION_UNKNOWN")
    if requested_source_contract_version is not None:
        requested_contract = str(requested_source_contract_version).strip()
        if not requested_contract or requested_contract.lower() in {"unknown", "pending"}:
            return result("SOURCE_RIGHTS_CONTRACT_VERSION_UNKNOWN")
        if requested_contract != source_contract_version.strip():
            return result("SOURCE_RIGHTS_CONTRACT_VERSION_MISMATCH")
    evidence = permission.get("evidence")
    valid_evidence, evidence_ref = _validate_evidence(evidence)
    if not valid_evidence:
        return result("SOURCE_RIGHTS_EVIDENCE_MISSING")
    if (evidence.get("terms_version") != terms_version.strip()
            or evidence.get("terms_document_sha256", "").lower()
            != terms_document_sha256.lower()):
        return result("SOURCE_RIGHTS_TERMS_VERSION_MISMATCH", evidence_ref)
    if not _scope_matches(evidence, source_id=source_key, dataset=dataset_key,
                          frequency=frequency_key, purpose=purpose_key,
                          licensee=licensee.strip(), environment=environment.strip(),
                          product_id=product_id.strip(),
                          source_contract_version=source_contract_version.strip()):
        return result("SOURCE_RIGHTS_EVIDENCE_SCOPE_MISMATCH", evidence_ref)

    try:
        now = checked_at.astimezone(timezone.utc)
        effective_from = _as_aware_datetime(evidence["effective_from"], "effective_from")
        effective_to = _as_aware_datetime(evidence["effective_to"], "effective_to")
        if now < effective_from:
            return result("SOURCE_RIGHTS_NOT_YET_EFFECTIVE", evidence_ref)
        if now > effective_to:
            return result("SOURCE_RIGHTS_EXPIRED", evidence_ref)
    except (TypeError, ValueError):
        return result("SOURCE_RIGHTS_EVIDENCE_INVALID", evidence_ref)

    requested_ops = list(PURPOSE_OPERATIONS[purpose_key])
    for op in extra_ops:
        if op not in requested_ops:
            requested_ops.append(op)
    permissions = permission.get("permissions")
    if not isinstance(permissions, dict):
        return result("SOURCE_RIGHTS_EVIDENCE_MISSING", evidence_ref)
    for op in requested_ops:
        state = permissions.get(op, "unconfirmed")
        if state == "denied":
            return result("SOURCE_RIGHTS_PERMISSION_DENIED", evidence_ref)
        if state != "allowed":
            return result("SOURCE_RIGHTS_PERMISSION_UNCONFIRMED", evidence_ref)

    if "local_storage" in requested_ops:
        retention_until = evidence.get("retention_until")
        if retention_until is None:
            return result("SOURCE_RIGHTS_EVIDENCE_INVALID", evidence_ref)
        try:
            if now > _as_aware_datetime(retention_until, "retention_until"):
                return result("SOURCE_RIGHTS_RETENTION_EXPIRED", evidence_ref)
        except (TypeError, ValueError):
            return result("SOURCE_RIGHTS_EVIDENCE_INVALID", evidence_ref)

    return _decision(allowed=True, code="SOURCE_RIGHTS_APPROVED", source_id=source_key,
                     dataset=dataset_key, frequency=frequency_key,
                     purpose=purpose_key, checked_at=checked_at,
                     evidence_ref=evidence_ref)


def require_source_rights(*args: Any, **kwargs: Any) -> RightsDecision:
    """Return the approved decision or raise a stable fail-closed exception."""
    decision = check_source_rights(*args, **kwargs)
    if not decision.allowed:
        raise SourceRightsBlocked(decision)
    return decision
