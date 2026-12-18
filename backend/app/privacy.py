"""What a role without the clinical-view permission may see of a case (the Auditor).

Pure functions, no database and no web framework. `redact_case` returns a copy of a case with the caller's and the
patient's name and phone masked and every clinical field removed. It is applied to REST reads and to the live
WebSocket "case" messages, so there is one definition of what is hidden.
"""

import copy

MASK = "•••"

# Fields that are health data (or free text about the patient). They are removed, not masked.
CLINICAL_FIELDS = (
    "patient_age", "patient_sex", "patient_conditions", "patient_allergies",
    "assessment_note", "doctor_decision_note", "needed_specialty", "needed_specialty_id", "outcome_note", "feedback_comment", "emergency_type",
)
# Lists of clinical records, only present on a case's detail.
CLINICAL_LISTS = ("vitals", "guidance", "treatment_updates", "body_marks", "caller_photos")


def mask_name(name: str | None) -> str | None:
    if not name:
        return name
    return name[0] + MASK


def mask_phone(phone: str | None) -> str | None:
    if not phone:
        return phone
    digits = [ch for ch in phone if ch.isdigit()]
    return "••••••" + "".join(digits[-2:]) if len(digits) > 2 else MASK


def redact_case(case: dict) -> dict:
    out = copy.deepcopy(case)
    for key in ("caller_name", "patient_name"):
        if key in out:
            out[key] = mask_name(out[key])
    for key in ("caller_phone", "patient_phone"):
        if key in out:
            out[key] = mask_phone(out[key])
    for key in CLINICAL_FIELDS:
        if key in out:
            out[key] = None
    if "patient_age_approx" in out:
        out["patient_age_approx"] = 0
    for key in CLINICAL_LISTS:
        out.pop(key, None)
    out.pop("guidance_count", None)
    pre = out.get("prealert")
    if pre:
        pre["assessment_note"] = None
        pre["needed_specialty"] = None
        pre["decline_note"] = None
    for link in out.get("duplicate_links") or []:
        link["other_caller_name"] = mask_name(link.get("other_caller_name"))
        link["other_caller_phone"] = mask_phone(link.get("other_caller_phone"))
    for merged in out.get("merged_cases") or []:
        merged["caller_name"] = mask_name(merged.get("caller_name"))
        merged["caller_phone"] = mask_phone(merged.get("caller_phone"))
    for event in out.get("events") or []:
        event["note"] = redact_event_note(event.get("kind"), event.get("to_status"), event.get("note"), out.get("outcome"))
    return out


def redact_event_note(kind: str | None, to_status: str | None, note: str | None, outcome: str | None) -> str | None:
    """A case event's note as a role without clinical view may see it (also used by the audit-log viewer)."""
    if kind == "ADDITIONAL_CALLER":
        return "Additional caller (details hidden)"
    if kind == "AUTO_PRIORITY":
        return "Priority set automatically (details hidden)"
    if kind in ("CLINICAL", "PATIENT"):
        return "Clinical details updated"
    if to_status in ("CLOSED", "CLOSED_NO_TRANSPORT") and outcome:
        return f"Outcome: {outcome.lower().replace('_', ' ')}"
    return note
