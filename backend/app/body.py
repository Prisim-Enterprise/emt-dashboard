"""The fixed list of body areas and findings a doctor can mark on a case's body figure.

Left and right are the patient's own (the figure faces the viewer, so the patient's left is on the viewer's right).
A mark is health information about the patient: it is hidden from roles without clinical view (see privacy.py).
"""

from enum import Enum


class Region(str, Enum):
    HEAD = "HEAD"
    FACE = "FACE"
    NECK = "NECK"
    CHEST_R = "CHEST_R"
    CHEST_L = "CHEST_L"
    ABDOMEN_UPPER = "ABDOMEN_UPPER"
    ABDOMEN_LOWER = "ABDOMEN_LOWER"
    PELVIS = "PELVIS"
    SHOULDER_R = "SHOULDER_R"
    SHOULDER_L = "SHOULDER_L"
    UPPER_ARM_R = "UPPER_ARM_R"
    UPPER_ARM_L = "UPPER_ARM_L"
    FOREARM_R = "FOREARM_R"
    FOREARM_L = "FOREARM_L"
    HAND_R = "HAND_R"
    HAND_L = "HAND_L"
    THIGH_R = "THIGH_R"
    THIGH_L = "THIGH_L"
    KNEE_R = "KNEE_R"
    KNEE_L = "KNEE_L"
    LOWER_LEG_R = "LOWER_LEG_R"
    LOWER_LEG_L = "LOWER_LEG_L"
    FOOT_R = "FOOT_R"
    FOOT_L = "FOOT_L"
    UPPER_BACK = "UPPER_BACK"
    LOWER_BACK = "LOWER_BACK"


class Finding(str, Enum):
    PAIN = "PAIN"
    BLEEDING = "BLEEDING"
    WOUND = "WOUND"
    SUSPECTED_FRACTURE = "SUSPECTED_FRACTURE"
    BURN = "BURN"
    SWELLING = "SWELLING"
    NUMBNESS_WEAKNESS = "NUMBNESS_WEAKNESS"
    OTHER = "OTHER"
