"""The fixed list of emergency types an SOS may carry, and the suggested priority each one starts with.

The defaults are placeholders until operations confirms them. After first start the mapping lives in the
`priority_rules` table and is edited on the Rules page; this module only seeds it and names the types.
A type is health information about the patient: it is hidden from roles without clinical view (see privacy.py).
"""

from enum import Enum


class EmergencyType(str, Enum):
    NOT_BREATHING = "NOT_BREATHING"
    BREATHING_DIFFICULTY = "BREATHING_DIFFICULTY"
    UNCONSCIOUS = "UNCONSCIOUS"
    CHEST_PAIN = "CHEST_PAIN"
    SEVERE_BLEEDING = "SEVERE_BLEEDING"
    ROAD_ACCIDENT = "ROAD_ACCIDENT"
    STROKE_SIGNS = "STROKE_SIGNS"
    SEIZURE = "SEIZURE"
    BURNS = "BURNS"
    PREGNANCY = "PREGNANCY"
    FALL_INJURY = "FALL_INJURY"
    OTHER = "OTHER"


EMERGENCY_LABEL: dict[str, str] = {
    "NOT_BREATHING": "Not breathing",
    "BREATHING_DIFFICULTY": "Breathing difficulty",
    "UNCONSCIOUS": "Unconscious",
    "CHEST_PAIN": "Chest pain",
    "SEVERE_BLEEDING": "Severe bleeding",
    "ROAD_ACCIDENT": "Road accident",
    "STROKE_SIGNS": "Stroke signs",
    "SEIZURE": "Seizure",
    "BURNS": "Burns",
    "PREGNANCY": "Pregnancy / childbirth",
    "FALL_INJURY": "Fall / injury",
    "OTHER": "Other",
}

DEFAULT_PRIORITY: dict[str, str] = {
    "NOT_BREATHING": "CRITICAL", "UNCONSCIOUS": "CRITICAL", "CHEST_PAIN": "CRITICAL", "SEVERE_BLEEDING": "CRITICAL", "STROKE_SIGNS": "CRITICAL",
    "BREATHING_DIFFICULTY": "HIGH", "ROAD_ACCIDENT": "HIGH", "SEIZURE": "HIGH", "BURNS": "HIGH", "PREGNANCY": "HIGH",
    "FALL_INJURY": "NORMAL", "OTHER": "NORMAL",
}

# The actor on the case event that records an automatic priority.
AUTO_ACTOR = "system:priority-rules"
