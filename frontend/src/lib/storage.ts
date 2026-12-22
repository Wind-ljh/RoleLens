/**
 * Local-only browser storage helpers per `docs/PHASE4_5_SPEC.md` §1.4.
 *
 * Red line: Delivery contact fields (real name / email / phone) NEVER enter
 * `resumes.parsed_chunks`, RecommendationService, BM25/Vector retrieval, or LLM prompts.
 */
import type { UserProfile } from "@/types/api";

export interface DeliveryContact {
  contact_name: string;
  contact_email: string;
  contact_phone: string;
}

export interface MailDraft {
  to: string;
  subject: string;
  body: string;
  updatedAt: string;
}

const AUTH_TOKEN_KEY = "jobpilot_auth_token";
const DELIVERY_CONTACT_PREFIX = "jobpilot_delivery_contact_";
const MAIL_DRAFT_PREFIX = "jobpilot_mail_draft_";
const ONBOARDING_DONE_KEY = "jobpilot_onboarding_done";
const GUIDE_DISMISSED_KEY = "jobpilot_guide_dismissed";
export const MAILTO_SAFE_MAX_LENGTH = 1800;

export const PLACEHOLDER_NAME = "{{CANDIDATE_NAME}}";
export const PLACEHOLDER_EMAIL = "{{CONTACT_EMAIL}}";
export const PLACEHOLDER_PHONE = "{{CONTACT_PHONE}}";

function escapeRegExp(input: string): string {
  return input.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Local Re-hydration: replace LLM placeholders with real DeliveryContact values
 * strictly inside the browser before rendering/copying.
 */
export function rehydratePlaceholders(
  text: string,
  contact: DeliveryContact,
): string {
  const safeName = contact.contact_name.trim() || "（请补充姓名）";
  const safeEmail = contact.contact_email.trim() || "（请补充邮箱）";
  const safePhone = contact.contact_phone.trim();
  return text
    .replaceAll(PLACEHOLDER_NAME, safeName)
    .replaceAll(PLACEHOLDER_EMAIL, safeEmail)
    .replaceAll(PLACEHOLDER_PHONE, safePhone);
}

/**
 * Reverse scrub before sending any user-edited draft back to AI polish.
 */
export function sanitizeBeforeAiPolish(
  text: string,
  contact: DeliveryContact,
): string {
  let out = text;
  const pairs: Array<[string, string]> = [
    [contact.contact_email.trim(), PLACEHOLDER_EMAIL],
    [contact.contact_phone.trim(), PLACEHOLDER_PHONE],
    [contact.contact_name.trim(), PLACEHOLDER_NAME],
  ];
  for (const [raw, token] of pairs) {
    if (raw.length >= 2) {
      out = out.replace(new RegExp(escapeRegExp(raw), "g"), token);
    }
  }
  return out;
}

export function isGuideDismissed(): boolean {
  try {
    return window.localStorage.getItem(GUIDE_DISMISSED_KEY) === "1";
  } catch {
    return false;
  }
}

export function setGuideDismissed(dismissed: boolean): void {
  try {
    if (dismissed) window.localStorage.setItem(GUIDE_DISMISSED_KEY, "1");
    else window.localStorage.removeItem(GUIDE_DISMISSED_KEY);
  } catch {
    // Ignore
  }
}

export function loadAuthToken(): string | null {
  try {
    const val = window.localStorage.getItem(AUTH_TOKEN_KEY);
    return val && val.trim() ? val.trim() : null;
  } catch {
    return null;
  }
}

export function saveAuthToken(token: string): void {
  try {
    window.localStorage.setItem(AUTH_TOKEN_KEY, token);
  } catch {
    // Ignore
  }
}

export function clearAuthToken(): void {
  try {
    window.localStorage.removeItem(AUTH_TOKEN_KEY);
  } catch {
    // Ignore
  }
}

function contactKeyFor(userId?: string | null): string {
  return `${DELIVERY_CONTACT_PREFIX}${userId?.trim() || "anon"}`;
}

function draftKeyFor(jobId: string, userId?: string | null): string {
  return `${MAIL_DRAFT_PREFIX}${userId?.trim() || "anon"}_${jobId}`;
}

export function loadDeliveryContact(userId?: string | null): DeliveryContact {
  try {
    const raw = window.localStorage.getItem(contactKeyFor(userId));
    if (!raw) return { contact_name: "", contact_email: "", contact_phone: "" };
    const parsed = JSON.parse(raw) as Partial<DeliveryContact>;
    return {
      contact_name: typeof parsed.contact_name === "string" ? parsed.contact_name : "",
      contact_email: typeof parsed.contact_email === "string" ? parsed.contact_email : "",
      contact_phone: typeof parsed.contact_phone === "string" ? parsed.contact_phone : "",
    };
  } catch {
    return { contact_name: "", contact_email: "", contact_phone: "" };
  }
}

export function saveDeliveryContact(contact: DeliveryContact, userId?: string | null): void {
  try {
    window.localStorage.setItem(contactKeyFor(userId), JSON.stringify(contact));
  } catch {
    // Ignore storage quota errors gracefully
  }
}

export function clearDeliveryContact(userId?: string | null): void {
  try {
    window.localStorage.removeItem(contactKeyFor(userId));
  } catch {
    // Ignore
  }
}

/**
 * Prefer backend-persisted contact card fields from `user_profiles`,
 * falling back to user-scoped local browser cache when not yet populated.
 */
export function resolveDeliveryContact(profile: UserProfile | null): DeliveryContact {
  const local = loadDeliveryContact(profile?.id);
  return {
    contact_name: (profile?.contact_name ?? "").trim() || local.contact_name,
    contact_email: (profile?.contact_email ?? "").trim() || local.contact_email,
    contact_phone: (profile?.contact_phone ?? "").trim() || local.contact_phone,
  };
}

export function loadMailDraft(jobId: string, userId?: string | null): MailDraft | null {
  try {
    const raw = window.localStorage.getItem(draftKeyFor(jobId, userId));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<MailDraft>;
    if (
      typeof parsed.to === "string" &&
      typeof parsed.subject === "string" &&
      typeof parsed.body === "string"
    ) {
      return {
        to: parsed.to,
        subject: parsed.subject,
        body: parsed.body,
        updatedAt: typeof parsed.updatedAt === "string" ? parsed.updatedAt : new Date().toISOString(),
      };
    }
    return null;
  } catch {
    return null;
  }
}

export function saveMailDraft(
  jobId: string,
  draft: Omit<MailDraft, "updatedAt">,
  userId?: string | null,
): MailDraft {
  const saved: MailDraft = {
    ...draft,
    updatedAt: new Date().toISOString(),
  };
  try {
    window.localStorage.setItem(draftKeyFor(jobId, userId), JSON.stringify(saved));
  } catch {
    // Ignore
  }
  return saved;
}

export function clearMailDraft(jobId: string, userId?: string | null): void {
  try {
    window.localStorage.removeItem(draftKeyFor(jobId, userId));
  } catch {
    // Ignore
  }
}

export function isOnboardingDone(): boolean {
  try {
    return window.localStorage.getItem(ONBOARDING_DONE_KEY) === "1";
  } catch {
    return false;
  }
}

export function markOnboardingDone(): void {
  try {
    window.localStorage.setItem(ONBOARDING_DONE_KEY, "1");
  } catch {
    // Ignore
  }
}

/**
 * Pure local template assembly for standard email subjects (zero AI involved).
 */
export function buildStandardEmailSubject(
  jobTitle: string,
  contact: DeliveryContact,
  profile: UserProfile | null,
): string {
  const parts: string[] = [`应聘 ${jobTitle}`];
  if (contact.contact_name.trim()) parts.push(contact.contact_name.trim());
  const bg: string[] = [];
  if (profile?.education_level) bg.push(profile.education_level);
  if (profile?.graduation_cohort) bg.push(`${profile.graduation_cohort} 届`);
  if (bg.length > 0) parts.push(bg.join(" · "));
  if (profile?.available_months && profile.available_months > 0) {
    parts.push(`可实习 ${profile.available_months} 个月`);
  }
  return parts.join(" - ");
}

/**
 * Deterministic local initial application email template using local DeliveryContact re-hydration.
 */
export function buildInitialCoverLetter(
  jobTitle: string,
  companyName: string | null,
  matchedSkills: string[],
  contact: DeliveryContact,
  profile: UserProfile | null,
): string {
  const displayName = contact.contact_name.trim() || "（请在简历页补充姓名）";
  const displayCompany = companyName?.trim() || "贵司";
  const cohortText = profile?.graduation_cohort ? `${profile.graduation_cohort} 届` : "在校";
  const eduText = profile?.education_level || "本科";
  const skillHighlight =
    matchedSkills.length > 0
      ? `掌握 ${matchedSkills.slice(0, 4).join("、")} 等与岗位高度契合的技能，`
      : "具备扎实的相关专业基础与项目实践经验，";
  const monthsText =
    profile?.available_months && profile.available_months > 0
      ? `可持续实习 ${profile.available_months} 个月以上，`
      : "时间安排充裕，可尽快沟通到岗，";

  const signatureParts = [displayName];
  if (contact.contact_email.trim()) signatureParts.push(contact.contact_email.trim());
  if (contact.contact_phone.trim()) signatureParts.push(contact.contact_phone.trim());

  return [
    "您好！",
    "",
    `我是${cohortText}${eduText}生${displayName}，看到${displayCompany}正在招聘「${jobTitle}」，非常希望能够加入团队实习与贡献。`,
    `在校期间我${skillHighlight}${monthsText}附件为我的个人简历，期待您的回复！`,
    "",
    "此致",
    "敬礼！",
    signatureParts.join(" · "),
  ].join("\n");
}
