import type { BodyFinding, BodyRegion } from "./types";

/** Display copy of backend/app/body.py. Left/right are the patient's own. */
export const REGION_LABEL: Record<BodyRegion, string> = {
  HEAD: "Head", FACE: "Face", NECK: "Neck", CHEST_R: "Right chest", CHEST_L: "Left chest",
  ABDOMEN_UPPER: "Upper abdomen", ABDOMEN_LOWER: "Lower abdomen", PELVIS: "Pelvis / hips",
  SHOULDER_R: "Right shoulder", SHOULDER_L: "Left shoulder", UPPER_ARM_R: "Right upper arm", UPPER_ARM_L: "Left upper arm",
  FOREARM_R: "Right forearm", FOREARM_L: "Left forearm", HAND_R: "Right hand", HAND_L: "Left hand",
  THIGH_R: "Right thigh", THIGH_L: "Left thigh", KNEE_R: "Right knee", KNEE_L: "Left knee",
  LOWER_LEG_R: "Right lower leg", LOWER_LEG_L: "Left lower leg", FOOT_R: "Right foot", FOOT_L: "Left foot",
  UPPER_BACK: "Upper back", LOWER_BACK: "Lower back",
};

export const FINDING_LABEL: Record<BodyFinding, string> = {
  PAIN: "Pain", BLEEDING: "Bleeding", WOUND: "Wound", SUSPECTED_FRACTURE: "Suspected fracture", BURN: "Burn",
  SWELLING: "Swelling", NUMBNESS_WEAKNESS: "Numbness / weakness", OTHER: "Other",
};

/** Findings shown with the red "urgent" pin. */
export const URGENT_FINDINGS: BodyFinding[] = ["BLEEDING", "SUSPECTED_FRACTURE", "BURN"];

/** Areas drawn only on the back view, and only on the front view. */
export const BACK_REGIONS: BodyRegion[] = ["UPPER_BACK", "LOWER_BACK"];
export const FRONT_ONLY: BodyRegion[] = ["FACE", "CHEST_R", "CHEST_L", "ABDOMEN_UPPER", "ABDOMEN_LOWER"];
