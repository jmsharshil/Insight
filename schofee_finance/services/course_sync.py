"""
schofee_finance/services/course_sync.py
───────────────────────────────────────
Creates one SchoFee course per month-wise sub fee structure
(`FeeStructureMonthPlan`) in a single sync flow when SchoFee's Create Course API
is enabled (`settings.SCHOFEE_CREATE_COURSE_ENABLED = True`).

When SchoFee has not yet enabled the Create Course API, leaves each sub-structure
in `schofee_sync_status = 'pending'` with its ready-to-send payload so the moment
SchoFee enables the endpoint, calling `POST /api/v1/fee-structures/<uuid>/sync-schofee-courses/`
(or saving a FeeStructure) creates all N month-wise courses on SchoFee automatically.
"""

import hashlib
import json
import logging
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.utils import timezone

from fees.models import FeeStructureMonthPlan
from schofee_finance.models import CourseMapping
from schofee_finance.services.client import SchoFeeClient

logger = logging.getLogger(__name__)


def _resolve_local_course_slug(fee_structure) -> str:
    level_name = (
        getattr(getattr(fee_structure, "level", None), "name", "")
        or getattr(getattr(fee_structure, "course", None), "name", "")
        or ""
    ).upper().replace(" ", "")
    if "CSEET" in level_name:
        return "cseet"
    if "EXECUTIVE" in level_name:
        return "cs_executive"
    if "PROFESSIONAL" in level_name:
        return "cs_professional"
    return (getattr(fee_structure, "name", "") or "course").lower()[:50]


def _resolve_course_tenure(fee_structure, fallback_months: Optional[int] = None) -> int:
    """
    Use `fee_structure.course_tenure` whenever configured (so all SchoFee courses
    created from this FeeStructure share the same courseTenure). Fall back to
    `fallback_months` (or SCHOFEE_DEFAULT_COURSE_TENURE) when unset.
    """
    raw_tenure = getattr(fee_structure, "course_tenure", None) if fee_structure else None
    if raw_tenure is not None:
        try:
            tenure_int = int(raw_tenure)
            if tenure_int > 0:
                return tenure_int
        except (TypeError, ValueError):
            pass
    if fallback_months is not None and int(fallback_months) > 0:
        return int(fallback_months)
    return int(getattr(settings, "SCHOFEE_DEFAULT_COURSE_TENURE", 6))


def build_schofee_fee_structure_course_payload(
    fee_structure,
    plans: Optional[List[FeeStructureMonthPlan]] = None,
) -> Dict[str, Any]:
    """
    Build the exact SchoFee `POST /v1/courses` payload for a `FeeStructure`
    with EMI-wise fee mapping (`courseFeesByEmi`):
      {
        "courseName": "CS_PROFESSIONAL_JUNE_27",
        "courseTenure": 6,
        "courseFees": 55000,
        "courseType": 1,
        "isItJobGuaranteed": false,
        "isActive": true,
        "numberOfEmis": [2, 4],
        "courseFeesByEmi": {
          "2": 56650,
          "4": 57750
        }
      }
    """
    if plans is None:
        plans = list(
            FeeStructureMonthPlan.objects.filter(
                fee_structure=fee_structure,
                is_active=True,
            ).order_by("months")
        )

    course_name = (
        getattr(fee_structure, "name", "")
        or getattr(getattr(fee_structure, "course", None), "name", "")
        or "Course"
    ).strip()
    number_of_emis = [int(p.months) for p in plans]
    course_fees_by_emi = {
        str(int(p.months)): int(round(float(p.schofee_total_amount)))
        for p in plans
    }
    if plans:
        base_fees = int(round(float(plans[0].schofee_base_amount)))
        course_tenure = _resolve_course_tenure(fee_structure, fallback_months=max(number_of_emis))
    else:
        base_fees = int(round(float(getattr(fee_structure, "total_amount", 0) or 0)))
        course_tenure = _resolve_course_tenure(fee_structure)

    course_type = int(getattr(settings, "SCHOFEE_DEFAULT_COURSE_TYPE", 1))
    is_job_guaranteed = bool(getattr(settings, "SCHOFEE_IS_JOB_GUARANTEED", False))
    is_active = bool(getattr(fee_structure, "is_active", True))

    return {
        "courseName": course_name,
        "courseTenure": course_tenure,
        "courseFees": base_fees,
        "courseType": course_type,
        "isItJobGuaranteed": is_job_guaranteed,
        "isActive": is_active,
        "numberOfEmis": number_of_emis,
        "courseFeesByEmi": course_fees_by_emi,
    }


def build_schofee_course_payload(month_plan: FeeStructureMonthPlan) -> Dict[str, Any]:
    """
    Build the SchoFee `POST /v1/courses` payload for a single `FeeStructureMonthPlan`.
    `courseTenure` uses `fee_structure.course_tenure` if set (so all month courses
    for that FeeStructure receive the same courseTenure), falling back to `month_plan.months`.
    """
    fs = month_plan.fee_structure
    course_type = int(getattr(settings, "SCHOFEE_DEFAULT_COURSE_TYPE", 1))
    is_job_guaranteed = bool(getattr(settings, "SCHOFEE_IS_JOB_GUARANTEED", False))
    is_active = bool(month_plan.is_active and (fs.is_active if fs else True))
    months = int(month_plan.months)
    course_tenure = _resolve_course_tenure(fs, fallback_months=months)
    total_fee = int(round(float(month_plan.schofee_total_amount)))

    return {
        "courseName": month_plan.name,
        "courseTenure": course_tenure,
        "courseFees": int(round(float(month_plan.schofee_base_amount))),
        "courseType": course_type,
        "isItJobGuaranteed": is_job_guaranteed,
        "isActive": is_active,
        "numberOfEmis": [months],
        "courseFeesByEmi": {str(months): total_fee},
    }


def _extract_item_course_id(item: Dict[str, Any]) -> str:
    nested = item.get("course") if isinstance(item.get("course"), dict) else {}
    return str(
        item.get("id")
        or item.get("courseId")
        or item.get("courseID")
        or nested.get("id")
        or nested.get("courseId")
        or ""
    ).strip()


def sync_fee_structure_courses_to_schofee(
    fee_structure,
    *,
    force: bool = False,
    client: SchoFeeClient = None,
) -> Dict[str, Any]:
    """
    Sync all active `FeeStructureMonthPlan` rows for `fee_structure` to SchoFee
    by creating one SchoFee course per selected month (`<NAME>_2M`, `<NAME>_4M`, ...)
    using the `courseFeesByEmi` payload:
      {
        "courseName": "<NAME>_2M",
        "courseTenure": 2,
        "courseFees": 55000,
        "courseType": 1,
        "isItJobGuaranteed": false,
        "isActive": true,
        "numberOfEmis": [2],
        "courseFeesByEmi": {"2": 56650}
      }

    Sending one `POST /v1/courses` call per month plan ensures each course on SchoFee
    gets its distinct `_2M` / `_4M` suffix in `courseName` (since a single multi-EMI
    request assigns the same `courseName` to all split courses on SchoFee).
    Parses both SchoFee's paginated `items[]` response and single-object responses.
    """
    plans: List[FeeStructureMonthPlan] = list(
        FeeStructureMonthPlan.objects.filter(
            fee_structure=fee_structure,
            is_active=True,
        ).order_by("months")
    )
    if not plans:
        return {
            "enabled": bool(getattr(settings, "SCHOFEE_CREATE_COURSE_ENABLED", False)),
            "total_plans": 0,
            "synced_count": 0,
            "pending_count": 0,
            "failed_count": 0,
            "schofee_course_ids": [],
            "payloads": [],
            "results": [],
        }

    create_api_enabled = bool(getattr(settings, "SCHOFEE_CREATE_COURSE_ENABLED", False))
    if not create_api_enabled:
        results = []
        payloads = []
        for plan in plans:
            p_payload = build_schofee_course_payload(plan)
            payloads.append(p_payload)
            results.append({
                "month_plan_id": str(plan.id),
                "months": plan.months,
                "name": plan.name,
                "course_code": plan.course_code,
                "schofee_total_amount": float(plan.schofee_total_amount),
                "status": plan.schofee_sync_status,
                "schofee_course_id": plan.schofee_course_id,
                "payload": p_payload,
                "note": "SchoFee Create Course API not yet enabled (set SCHOFEE_CREATE_COURSE_ENABLED=True).",
            })
        return {
            "enabled": False,
            "total_plans": len(plans),
            "synced_count": sum(1 for p in plans if p.schofee_sync_status == "synced"),
            "pending_count": sum(1 for p in plans if p.schofee_sync_status == "pending"),
            "failed_count": sum(1 for p in plans if p.schofee_sync_status == "failed"),
            "schofee_course_ids": [p.schofee_course_id for p in plans if p.schofee_course_id],
            "payloads": payloads,
            "results": results,
        }

    sf_client = client or SchoFeeClient()
    local_slug = _resolve_local_course_slug(fee_structure)
    results = []
    payloads = []
    synced_count = 0
    failed_count = 0

    for plan in plans:
        req_payload = build_schofee_course_payload(plan)
        payloads.append(req_payload)

        if plan.schofee_course_id and plan.schofee_sync_status == "synced" and not force:
            synced_count += 1
            results.append({
                "month_plan_id": str(plan.id),
                "months": plan.months,
                "name": plan.name,
                "course_code": plan.course_code,
                "schofee_total_amount": float(plan.schofee_total_amount),
                "status": "synced",
                "schofee_course_id": plan.schofee_course_id,
                "skipped_existing": True,
            })
            continue

        payload_hash = hashlib.sha1(
            json.dumps(req_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()[:10]
        idempotency_key = f"course-{fee_structure.id.hex[:12]}-{plan.months}m-{payload_hash}"

        try:
            resp = sf_client.create_course(
                course_name=req_payload["courseName"],
                course_tenure=req_payload["courseTenure"],
                course_fees=req_payload["courseFees"],
                number_of_emis=req_payload["numberOfEmis"],
                course_fees_by_emi=req_payload["courseFeesByEmi"],
                course_type=req_payload["courseType"],
                is_it_job_guaranteed=req_payload["isItJobGuaranteed"],
                is_active=req_payload["isActive"],
                idempotency_key=idempotency_key,
            )

            # SchoFee returns {"page": 1, "pageSize": 1, "totalCount": 1, "items": [{id, courseName, courseCode, courseFees, maxEmiMonths}]}
            matched_item: Optional[Dict[str, Any]] = None
            if isinstance(resp, dict) and isinstance(resp.get("items"), list):
                items_list = [it for it in resp["items"] if isinstance(it, dict)]
                for item in items_list:
                    raw_emi = item.get("maxEmiMonths") or item.get("numberOfEmis") or item.get("courseTenure")
                    if isinstance(raw_emi, list) and len(raw_emi) == 1:
                        raw_emi = raw_emi[0]
                    try:
                        if raw_emi is not None and int(raw_emi) == int(plan.months):
                            matched_item = item
                            break
                    except (TypeError, ValueError):
                        pass
                if matched_item is None and items_list:
                    matched_item = items_list[0]
            elif isinstance(resp, list) and resp and isinstance(resp[0], dict):
                matched_item = resp[0]

            if matched_item is not None:
                course_id = _extract_item_course_id(matched_item)
                returned_code = str(matched_item.get("courseCode") or "").strip()
                returned_name = str(matched_item.get("courseName") or plan.name).strip()
            elif isinstance(resp, dict):
                course_id = _extract_item_course_id(resp)
                nested_course = resp.get("course") if isinstance(resp.get("course"), dict) else {}
                returned_code = str(
                    resp.get("courseCode") or nested_course.get("courseCode") or ""
                ).strip()
                returned_name = str(
                    resp.get("courseName") or nested_course.get("courseName") or plan.name
                ).strip()
            else:
                course_id = ""
                returned_code = ""
                returned_name = plan.name

            if not course_id:
                raise ValueError(f"SchoFee Create Course response did not return a course id: {resp}")

            now_ts = timezone.now()
            plan.schofee_course_id = course_id
            if returned_code:
                plan.course_code = returned_code[:100]
            plan.schofee_sync_status = "synced"
            plan.schofee_synced_at = now_ts
            plan.schofee_sync_error = ""
            plan.save(update_fields=[
                "schofee_course_id",
                "course_code",
                "schofee_sync_status",
                "schofee_synced_at",
                "schofee_sync_error",
                "updated_at",
            ])

            CourseMapping.objects.update_or_create(
                schofee_course_id=course_id,
                defaults={
                    "schofee_course_name": returned_name[:255],
                    "schofee_course_code": plan.course_code[:100],
                    "schofee_course_fees": plan.schofee_total_amount,
                    "max_emi_months": plan.months,
                    "local_course_slug": f"{local_slug}_{plan.months}m"[:50],
                    "is_active": req_payload["isActive"],
                },
            )

            synced_count += 1
            results.append({
                "month_plan_id": str(plan.id),
                "months": plan.months,
                "name": plan.name,
                "course_code": plan.course_code,
                "schofee_total_amount": float(plan.schofee_total_amount),
                "status": "synced",
                "schofee_course_id": course_id,
                "payload": req_payload,
            })
        except Exception as exc:
            logger.error(
                "[SchoFee Course Sync] Failed creating course for %s (%sM): %s",
                fee_structure.name, plan.months, exc,
            )
            plan.schofee_sync_status = "failed"
            plan.schofee_sync_error = str(exc)
            plan.save(update_fields=["schofee_sync_status", "schofee_sync_error", "updated_at"])
            failed_count += 1
            results.append({
                "month_plan_id": str(plan.id),
                "months": plan.months,
                "name": plan.name,
                "course_code": plan.course_code,
                "schofee_total_amount": float(plan.schofee_total_amount),
                "status": "failed",
                "error": str(exc),
                "payload": req_payload,
            })

    return {
        "enabled": True,
        "total_plans": len(plans),
        "synced_count": synced_count,
        "pending_count": max(0, len(plans) - synced_count - failed_count),
        "failed_count": failed_count,
        "schofee_course_ids": [p.schofee_course_id for p in plans if p.schofee_course_id],
        "payloads": payloads,
        "results": results,
    }


def resolve_schofee_course_for_admission(
    admission,
    *,
    number_of_emis=None,
    explicit_course_id=None,
    allow_any_fallback: bool = False,
) -> Dict[str, Any]:
    """
    Resolve the exact SchoFee `course_id` and matching `FeeStructureMonthPlan` for an Admission.

    Resolution priority:
      1. Caller-supplied `explicit_course_id` (still attaches matching `FeeStructureMonthPlan` if found).
      2. `admission.fee_structure` -> `FeeStructureMonthPlan(months=number_of_emis, is_active=True)`:
         - Uses `month_plan.schofee_course_id` when synced.
         - If not yet synced and `SCHOFEE_CREATE_COURSE_ENABLED=True`, auto-syncs on the fly.
      3. `CourseMapping` matching `local_course_slug = f"{admission.course}_{number_of_emis}m"`.
      4. `CourseMapping` matching `local_course_slug = admission.course`.
      5. (Optional, when `allow_any_fallback=True`) First active `CourseMapping`.

    Returns:
      {
        "course_id": str | None,
        "month_plan": FeeStructureMonthPlan | None,
        "resolution_source": "explicit" | "fee_structure_month_plan" | "course_mapping_tenure" | "course_mapping_course" | "course_mapping_default" | None,
      }
    """
    months_int = None
    if number_of_emis is not None:
        try:
            months_int = int(number_of_emis)
        except (TypeError, ValueError):
            months_int = None

    # 1. Explicit course_id passed by caller
    if explicit_course_id:
        matched_plan = FeeStructureMonthPlan.objects.filter(
            schofee_course_id=explicit_course_id, is_active=True
        ).first()
        return {
            "course_id": str(explicit_course_id),
            "month_plan": matched_plan,
            "resolution_source": "explicit",
        }

    # Ensure admission has its FeeStructure assigned if possible
    fee_structure = getattr(admission, "fee_structure", None) if admission is not None else None
    if fee_structure is None and admission is not None:
        try:
            from onboarding.views import _assign_fee_structure
            _assign_fee_structure(admission)
            admission.refresh_from_db()
            fee_structure = getattr(admission, "fee_structure", None)
        except Exception:
            fee_structure = None

    # 2. Match exact FeeStructureMonthPlan for (admission.fee_structure, number_of_emis)
    matched_plan = None
    if fee_structure is not None and months_int is not None:
        matched_plan = FeeStructureMonthPlan.objects.filter(
            fee_structure=fee_structure,
            months=months_int,
            is_active=True,
        ).first()
        if matched_plan is None and fee_structure.installment_months:
            try:
                from fees.utils import sync_fee_structure_month_plans
                sync_fee_structure_month_plans(fee_structure)
                matched_plan = FeeStructureMonthPlan.objects.filter(
                    fee_structure=fee_structure,
                    months=months_int,
                    is_active=True,
                ).first()
            except Exception:
                matched_plan = None

        if matched_plan is not None:
            if not matched_plan.schofee_course_id and getattr(settings, "SCHOFEE_CREATE_COURSE_ENABLED", False):
                try:
                    sync_fee_structure_courses_to_schofee(fee_structure)
                    matched_plan.refresh_from_db()
                except Exception as exc:
                    logger.warning("[SchoFee Course Resolve] On-demand sync failed: %s", exc)
            if matched_plan.schofee_course_id:
                return {
                    "course_id": matched_plan.schofee_course_id,
                    "month_plan": matched_plan,
                    "resolution_source": "fee_structure_month_plan",
                }

    course_slug = getattr(admission, "course", None) if admission is not None else None

    # 3. CourseMapping for course + tenure slug (e.g. cseet_4m)
    if course_slug and months_int is not None:
        tenure_mapping = CourseMapping.objects.filter(
            local_course_slug=f"{course_slug}_{months_int}m",
            is_active=True,
        ).first()
        if tenure_mapping:
            return {
                "course_id": tenure_mapping.schofee_course_id,
                "month_plan": matched_plan,
                "resolution_source": "course_mapping_tenure",
            }

    # 4. CourseMapping for broad course slug (e.g. cseet)
    if course_slug:
        course_mapping = CourseMapping.objects.filter(
            local_course_slug=course_slug,
            is_active=True,
        ).first()
        if course_mapping:
            return {
                "course_id": course_mapping.schofee_course_id,
                "month_plan": matched_plan,
                "resolution_source": "course_mapping_course",
            }

    # 5. Optional default active CourseMapping fallback
    if allow_any_fallback:
        default_map = CourseMapping.objects.filter(is_active=True).first()
        if default_map:
            return {
                "course_id": default_map.schofee_course_id,
                "month_plan": matched_plan,
                "resolution_source": "course_mapping_default",
            }

    return {
        "course_id": None,
        "month_plan": matched_plan,
        "resolution_source": None,
    }
