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

import logging
from typing import Any, Dict, List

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


def build_schofee_course_payload(month_plan: FeeStructureMonthPlan) -> Dict[str, Any]:
    """
    Build the exact SchoFee `POST /v1/courses` payload for a single month sub-structure:
      {
        "courseName": "...",
        "courseShortDescription": "...",
        "courseTenure": <months>,
        "courseFees": <rounded schofee_total_amount>,
        "courseType": 1,
        "isItJobGuaranteed": false,
        "isActive": true,
        "numberOfEmis": [<months>]
      }
    """
    fs = month_plan.fee_structure
    raw_desc = (getattr(fs, "description", "") or "").strip() if fs else ""
    short_desc = raw_desc or f"{getattr(fs, 'name', '') or month_plan.name} - {month_plan.months} Months Installment Plan"
    course_type = int(getattr(settings, "SCHOFEE_DEFAULT_COURSE_TYPE", 1))
    is_job_guaranteed = bool(getattr(settings, "SCHOFEE_IS_JOB_GUARANTEED", False))
    is_active = bool(month_plan.is_active and (fs.is_active if fs else True))

    return {
        "courseName": month_plan.name,
        "courseShortDescription": short_desc[:250],
        "courseTenure": int(month_plan.months),
        "courseFees": int(round(float(month_plan.schofee_total_amount))),
        "courseType": course_type,
        "isItJobGuaranteed": is_job_guaranteed,
        "isActive": is_active,
        "numberOfEmis": [int(month_plan.months)],
    }


def sync_fee_structure_courses_to_schofee(
    fee_structure,
    *,
    force: bool = False,
    client: SchoFeeClient = None,
) -> Dict[str, Any]:
    """
    Sync all active `FeeStructureMonthPlan` rows for `fee_structure` to SchoFee
    in one batch call — creating 1 SchoFee course per selected month (e.g. 2 selected
    months -> 2 SchoFee courses).

    Returns a summary dict with counts and per-month results.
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
            "results": [],
        }

    create_api_enabled = bool(getattr(settings, "SCHOFEE_CREATE_COURSE_ENABLED", False))
    if not create_api_enabled:
        results = []
        for plan in plans:
            results.append({
                "month_plan_id": str(plan.id),
                "months": plan.months,
                "name": plan.name,
                "course_code": plan.course_code,
                "schofee_total_amount": float(plan.schofee_total_amount),
                "status": plan.schofee_sync_status,
                "schofee_course_id": plan.schofee_course_id,
                "payload": build_schofee_course_payload(plan),
                "note": "SchoFee Create Course API not yet enabled (set SCHOFEE_CREATE_COURSE_ENABLED=True once SchoFee provides the endpoint).",
            })
        return {
            "enabled": False,
            "total_plans": len(plans),
            "synced_count": sum(1 for p in plans if p.schofee_sync_status == "synced"),
            "pending_count": sum(1 for p in plans if p.schofee_sync_status == "pending"),
            "failed_count": sum(1 for p in plans if p.schofee_sync_status == "failed"),
            "results": results,
        }

    sf_client = client or SchoFeeClient()
    local_slug = _resolve_local_course_slug(fee_structure)
    results = []
    synced_count = 0
    failed_count = 0

    for plan in plans:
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

        idempotency_key = f"course-{fee_structure.id.hex[:12]}-{plan.months}m"
        req_payload = build_schofee_course_payload(plan)
        try:
            resp = sf_client.create_course(
                course_name=req_payload["courseName"],
                course_short_description=req_payload["courseShortDescription"],
                course_tenure=req_payload["courseTenure"],
                course_fees=req_payload["courseFees"],
                number_of_emis=req_payload["numberOfEmis"],
                course_type=req_payload["courseType"],
                is_it_job_guaranteed=req_payload["isItJobGuaranteed"],
                is_active=req_payload["isActive"],
                idempotency_key=idempotency_key,
            )
            nested_course = resp.get("course") if isinstance(resp.get("course"), dict) else {}
            course_id = str(
                resp.get("id")
                or resp.get("courseId")
                or resp.get("courseID")
                or nested_course.get("id")
                or nested_course.get("courseId")
                or ""
            ).strip()
            if not course_id:
                raise ValueError(f"SchoFee Create Course response did not return a course id: {resp}")

            returned_code = str(
                resp.get("courseCode") or nested_course.get("courseCode") or plan.course_code or ""
            ).strip()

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

            # Keep local CourseMapping catalog in sync for this month-wise SchoFee course
            CourseMapping.objects.update_or_create(
                schofee_course_id=course_id,
                defaults={
                    "schofee_course_name": plan.name,
                    "schofee_course_code": plan.course_code,
                    "schofee_course_fees": plan.schofee_total_amount,
                    "max_emi_months": plan.months,
                    "local_course_slug": f"{local_slug}_{plan.months}m"[:50],
                    "is_active": True,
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
            })

    return {
        "enabled": True,
        "total_plans": len(plans),
        "synced_count": synced_count,
        "pending_count": max(0, len(plans) - synced_count - failed_count),
        "failed_count": failed_count,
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
