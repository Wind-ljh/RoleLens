import { useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Award,
  Briefcase,
  Check,
  Compass,
  FileText,
  GraduationCap,
  Pencil,
  Plus,
  Puzzle,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Trash2,
  Upload,
  X,
  Zap,
} from "lucide-react";

import type {
  CopilotActionType,
  ResumeChunk,
  ResumeDetail,
  ResumeSummary,
  UserProfile,
} from "@/types/api";
import { api } from "@/lib/api";
import {
  clearDeliveryContact,
  resolveDeliveryContact,
  saveDeliveryContact,
  type DeliveryContact,
} from "@/lib/storage";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

const SECTION_META: ReadonlyArray<{
  key: string;
  label: string;
  icon: typeof GraduationCap;
  badgeCls: string;
  alwaysShow: boolean;
}> = [
  {
    key: "education",
    label: "教育背景",
    icon: GraduationCap,
    badgeCls: "bg-sky-50 border-sky-200 text-sky-700",
    alwaysShow: true,
  },
  {
    key: "skills",
    label: "专业技能",
    icon: Zap,
    badgeCls: "bg-emerald-50 border-emerald-200 text-emerald-700",
    alwaysShow: true,
  },
  {
    key: "projects",
    label: "项目经历",
    icon: Puzzle,
    badgeCls: "bg-indigo-50 border-indigo-200 text-indigo-700",
    alwaysShow: true,
  },
  {
    key: "internships",
    label: "实习经历",
    icon: Briefcase,
    badgeCls: "bg-amber-50 border-amber-200 text-amber-700",
    alwaysShow: true,
  },
  {
    key: "awards",
    label: "荣誉奖项",
    icon: Award,
    badgeCls: "bg-rose-50 border-rose-200 text-rose-700",
    alwaysShow: false,
  },
  {
    key: "campus",
    label: "校园实践",
    icon: Compass,
    badgeCls: "bg-teal-50 border-teal-200 text-teal-700",
    alwaysShow: false,
  },
];

const JOB_TYPE_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "intern", label: "实习" },
  { value: "fulltime", label: "校招全职" },
  { value: "parttime", label: "兼职" },
  { value: "remote", label: "可远程" },
];

const EDU_OPTIONS = ["本科", "硕士", "博士", "大专"];
const COHORT_OPTIONS = ["2025", "2026", "2027", "2028", "2029"];

function cleanDisplayChunkText(raw: string): string {
  return raw
    .replace(/\[REDACTED\]/gi, "")
    .replace(/\[已隐藏[^\]]*\]/g, "")
    .replace(/\|\s*(?:联系方式|邮箱|电话|手机)\s*[:：]\s*(?=\||$)/g, "")
    .replace(/\s{2,}/g, " ")
    .replace(/^[·|\s]+|[·|\s]+$/g, "")
    .trim();
}

function readExtractedSkills(detail: ResumeDetail | null): string[] {
  const raw = (detail?.parsed_profile as { extracted_skills?: unknown } | null)
    ?.extracted_skills;
  if (!Array.isArray(raw)) return [];
  return raw.filter((it): it is string => typeof it === "string" && it.trim().length > 0);
}

export interface ResumeProfilePageProps {
  profile: UserProfile | null;
  resumes: ResumeSummary[];
  activeResumeId: string | null;
  onRefreshResumes: () => Promise<void>;
  onSelectResume: (resumeId: string) => Promise<void>;
  onProfileUpdated: (next: UserProfile) => void;
  onMatchingDataChanged?: () => void;
  onAskCopilot: (context: {
    actionType?: CopilotActionType;
    resumeId?: string | null;
    prompt?: string;
    jobTitle?: string;
    autoSend?: boolean;
  }) => void;
}

export function ResumeProfilePage({
  profile,
  resumes,
  activeResumeId,
  onRefreshResumes,
  onSelectResume,
  onProfileUpdated,
  onMatchingDataChanged,
  onAskCopilot,
}: ResumeProfilePageProps) {
  const { toast } = useToast();
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [detail, setDetail] = useState<ResumeDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [detailFailed, setDetailFailed] = useState(false);
  const detailRequest = useRef<AbortController | null>(null);
  const [uploading, setUploading] = useState(false);
  const [pasteBoxOpen, setPasteBoxOpen] = useState(false);
  const [pasteText, setPasteText] = useState("");
  const [pasteLabel, setPasteLabel] = useState("");
  const [submittingPaste, setSubmittingPaste] = useState(false);

  // Rename state
  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");

  // Section editing & re-parse state
  const [editingSection, setEditingSection] = useState<string | null>(null);
  const [sectionDrafts, setSectionDrafts] = useState<Record<string, string>>({});
  const [expandedOptionalSections, setExpandedOptionalSections] = useState<Set<string>>(
    new Set(),
  );
  const [savingChunks, setSavingChunks] = useState(false);
  const [reparsingId, setReparsingId] = useState<string | null>(null);

  // Skills card state
  const [skills, setSkills] = useState<string[]>([]);
  const [addingSkill, setAddingSkill] = useState(false);
  const [newSkillText, setNewSkillText] = useState("");

  // Independent DeliveryContactCard (persisted to user_profiles + localStorage cache)
  const [contact, setContact] = useState<DeliveryContact>(() =>
    resolveDeliveryContact(profile),
  );
  const [savingContact, setSavingContact] = useState(false);
  const [contactSavedHint, setContactSavedHint] = useState(false);

  // Profile preferences state
  const [educationLevel, setEducationLevel] = useState(profile?.education_level ?? "本科");
  const [graduationCohort, setGraduationCohort] = useState(profile?.graduation_cohort ?? "2027");
  const [targetJobTypes, setTargetJobTypes] = useState<string[]>(
    profile?.target_job_types ?? ["intern"],
  );
  const [targetCities, setTargetCities] = useState<string[]>(profile?.target_cities ?? []);
  const [cityInput, setCityInput] = useState("");
  const [availableMonths, setAvailableMonths] = useState<string>(
    profile?.available_months !== null && profile?.available_months !== undefined
      ? String(profile.available_months)
      : "",
  );
  const [expectedSalaryMin, setExpectedSalaryMin] = useState<string>(
    profile?.expected_salary_min !== null && profile?.expected_salary_min !== undefined
      ? String(profile.expected_salary_min)
      : "",
  );
  const [savingProfile, setSavingProfile] = useState(false);

  useEffect(() => {
    if (!profile) return;
    setEducationLevel(profile.education_level ?? "本科");
    setGraduationCohort(profile.graduation_cohort ?? "2027");
    setTargetJobTypes(profile.target_job_types ?? []);
    setTargetCities(profile.target_cities ?? []);
    setAvailableMonths(
      profile.available_months !== null && profile.available_months !== undefined
        ? String(profile.available_months)
        : "",
    );
    setExpectedSalaryMin(
      profile.expected_salary_min !== null && profile.expected_salary_min !== undefined
        ? String(profile.expected_salary_min)
        : "",
    );
    const synced = resolveDeliveryContact(profile);
    setContact(synced);
    saveDeliveryContact(synced, profile.id);
  }, [profile]);

  const loadActiveDetail = useCallback(async (resumeId: string | null) => {
    detailRequest.current?.abort();
    setDetailFailed(false);
    setDetail(null);
    setEditingSection(null);
    setNewSkillText("");
    setAddingSkill(false);
    setSectionDrafts({});
    setSkills([]);
    setLoadingDetail(Boolean(resumeId));
    if (!resumeId) return;
    const controller = new AbortController();
    detailRequest.current = controller;
    try {
      const d = await api.getResume(resumeId, controller.signal);
      if (controller.signal.aborted) return;
      setDetail(d);
      const grouped: Record<string, string[]> = {};
      for (const ch of d.resume_chunks) {
        // Strictly ignore personal header / summary / misc chunks so top contact info NEVER leaks into Projects!
        if (!SECTION_META.some((m) => m.key === ch.section)) continue;
        const cleaned = cleanDisplayChunkText(ch.text);
        if (!cleaned) continue;
        grouped[ch.section] = [...(grouped[ch.section] ?? []), cleaned];
      }
      const nextDrafts: Record<string, string> = {};
      const autoExpand = new Set<string>();
      for (const m of SECTION_META) {
        const joined = (grouped[m.key] ?? []).join("\n");
        nextDrafts[m.key] = joined;
        if (!m.alwaysShow && joined.trim()) {
          autoExpand.add(m.key);
        }
      }
      setExpandedOptionalSections(autoExpand);
      setSectionDrafts(nextDrafts);
      setSkills(readExtractedSkills(d));
    } catch {
      if (!controller.signal.aborted) setDetailFailed(true);
    } finally {
      if (!controller.signal.aborted) setLoadingDetail(false);
    }
  }, []);

  useEffect(() => {
    void loadActiveDetail(activeResumeId);
    return () => detailRequest.current?.abort();
  }, [activeResumeId, loadActiveDetail]);

  const handleUploadFile = async (file: File | null) => {
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (!lower.endsWith(".pdf") && !lower.endsWith(".docx")) {
      toast({ title: "请上传 PDF 或 DOCX 文件", variant: "error" });
      return;
    }
    setUploading(true);
    try {
      const uploaded = await api.uploadResume(file, {
        graduation_cohort: graduationCohort,
      });
      await onRefreshResumes();
      await onSelectResume(uploaded.id);
      onMatchingDataChanged?.();
      toast({
        title: "新版本简历已上传并激活",
        description: uploaded.version_label ?? uploaded.file_name,
        variant: "success",
      });
    } catch (err) {
      toast({
        title: "上传失败",
        description: err instanceof Error ? err.message : "请稍后重试",
        variant: "error",
      });
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  };

  const handleConfirmRename = async (id: string) => {
    const label = renameDraft.trim();
    if (!label) {
      setRenamingId(null);
      return;
    }
    try {
      await api.patchResume(id, { version_label: label });
      await onRefreshResumes();
      setDetail((prev) => (prev?.id === id ? { ...prev, version_label: label } : prev));
      toast({ title: "已更新版本名称", variant: "success" });
    } catch {
      toast({ title: "重命名失败", variant: "error" });
    } finally {
      setRenamingId(null);
    }
  };

  const handleDeleteResume = async (target: ResumeSummary) => {
    try {
      await api.deleteResume(target.id);
      await onRefreshResumes();
      onMatchingDataChanged?.();
      toast({
        title: "已删除简历版本",
        description: target.version_label || target.file_name,
        variant: "default",
      });
    } catch {
      toast({ title: "删除失败，请重试", variant: "error" });
    }
  };

  const handleReparseResume = async (targetId: string) => {
    const currentDetail = detailRequest.current;
    setReparsingId(targetId);
    try {
      const updated = await api.reparseResume(targetId);
      await onRefreshResumes();
      if (targetId === activeResumeId && currentDetail && !currentDetail.signal.aborted) {
        await loadActiveDetail(targetId);
      }
      onMatchingDataChanged?.();
      toast({
        title: "已按最新规则重新分块与提取技能",
        description: `识别核心技能 ${readExtractedSkills(updated).length} 项，已同步刷新匹配度。`,
        variant: "success",
      });
    } catch {
      toast({ title: "重新解析失败，请稍后重试", variant: "error" });
    } finally {
      setReparsingId(null);
    }
  };

  const handleSaveChunks = async () => {
    if (!detail) return;
    setSavingChunks(true);
    const nextChunks: ResumeChunk[] = [];
    let counter = 1;
    // Preserve hidden header/other chunks so future re-parses stay lossless
    for (const ch of detail.resume_chunks) {
      if (!SECTION_META.some((m) => m.key === ch.section)) {
        nextChunks.push({
          chunk_id: `r${counter}`,
          section: ch.section,
          text: ch.text,
        });
        counter += 1;
      }
    }
    for (const m of SECTION_META) {
      const lines = (sectionDrafts[m.key] ?? "")
        .split("\n")
        .map((l) => l.trim())
        .filter(Boolean);
      for (const line of lines) {
        nextChunks.push({
          chunk_id: `r${counter}`,
          section: m.key,
          text: line,
        });
        counter += 1;
      }
    }
    try {
      const currentDetail = detailRequest.current;
      const updated = await api.patchResume(detail.id, { resume_chunks: nextChunks });
      if (currentDetail && !currentDetail.signal.aborted) {
        setDetail(updated);
        setSkills(readExtractedSkills(updated));
        setEditingSection(null);
      }
      await onRefreshResumes();
      onMatchingDataChanged?.();
      toast({ title: "已保存简历校对内容", variant: "success" });
    } catch {
      toast({ title: "保存校对失败", variant: "error" });
    } finally {
      setSavingChunks(false);
    }
  };

  const persistSkills = async (nextSkills: string[]) => {
    setSkills(nextSkills);
    if (!detail) return;
    try {
      const nextProfile: Record<string, unknown> = {
        ...(detail.parsed_profile ?? {}),
        extracted_skills: nextSkills,
      };
      const updated = await api.patchResume(detail.id, { parsed_profile: nextProfile });
      setDetail((prev) => prev?.id === updated.id ? updated : prev);
      await onRefreshResumes();
      onMatchingDataChanged?.();
    } catch {
      toast({ title: "同步技能列表失败", variant: "error" });
    }
  };

  const handleAddSkill = () => {
    const cleaned = newSkillText.trim();
    if (!cleaned) return;
    if (skills.some((s) => s.toLowerCase() === cleaned.toLowerCase())) {
      setNewSkillText("");
      setAddingSkill(false);
      return;
    }
    void persistSkills([...skills, cleaned]);
    setNewSkillText("");
    setAddingSkill(false);
  };

  // Delivery contact handlers (persisted to isolated user_profiles fields + user-scoped local cache)
  const updateContactField = (field: keyof DeliveryContact, value: string) => {
    const next: DeliveryContact = { ...contact, [field]: value };
    setContact(next);
    saveDeliveryContact(next, profile?.id);
  };

  const handleSaveContact = async () => {
    setSavingContact(true);
    try {
      const updated = await api.patchProfile({
        contact_name: contact.contact_name.trim() || null,
        contact_email: contact.contact_email.trim() || null,
        contact_phone: contact.contact_phone.trim() || null,
      });
      onProfileUpdated(updated);
      saveDeliveryContact(
        {
          contact_name: updated.contact_name ?? "",
          contact_email: updated.contact_email ?? "",
          contact_phone: updated.contact_phone ?? "",
        },
        updated.id,
      );
      setContactSavedHint(true);
      window.setTimeout(() => setContactSavedHint(false), 2000);
      toast({ title: "投递名片已保存", description: "仅用于本地回填邮件落款，绝不会发送给 AI。", variant: "success" });
    } catch {
      toast({ title: "保存名片失败，请稍后重试", variant: "error" });
    } finally {
      setSavingContact(false);
    }
  };

  const handleClearContact = async () => {
    setSavingContact(true);
    try {
      const updated = await api.patchProfile({
        contact_name: null,
        contact_email: null,
        contact_phone: null,
      });
      onProfileUpdated(updated);
      clearDeliveryContact(updated.id);
      setContact({ contact_name: "", contact_email: "", contact_phone: "" });
      toast({ title: "已清空投递名片", variant: "default" });
    } catch {
      clearDeliveryContact(profile?.id);
      setContact({ contact_name: "", contact_email: "", contact_phone: "" });
      toast({ title: "已清空本地缓存名片", variant: "warning" });
    } finally {
      setSavingContact(false);
    }
  };

  const handleSaveProfile = async () => {
    setSavingProfile(true);
    try {
      const updated = await api.patchProfile({
        education_level: educationLevel,
        graduation_cohort: graduationCohort,
        target_job_types: targetJobTypes,
        target_cities: targetCities,
        available_months: availableMonths ? Number(availableMonths) : null,
        expected_salary_min: expectedSalaryMin ? Number(expectedSalaryMin) : null,
      });
      onProfileUpdated(updated);
      onMatchingDataChanged?.();
      toast({ title: "已保存长期求职偏好", variant: "success" });
    } catch {
      toast({ title: "保存偏好失败，请重试", variant: "error" });
    } finally {
      setSavingProfile(false);
    }
  };

  const isUnlimited =
    profile?.role === "admin" || Boolean(profile?.is_unlimited);
  const credits = profile?.credits ?? 10;
  const freeDailyRemaining = profile?.free_daily_advanced_remaining ?? 1;
  const freeDailyBasicLimit =
    profile?.free_daily_basic_limit ?? profile?.daily_quota_limit ?? 20;
  const freeDailyBasicRemaining =
    profile?.free_daily_basic_remaining ??
    Math.max(0, freeDailyBasicLimit - (profile?.daily_llm_calls ?? 0));

  return (
    <div className="flex-1 min-h-0 flex flex-col min-h-full lg:min-h-0 lg:overflow-hidden">
      {/* Header */}
      <header className="sticky top-14 md:top-[var(--workspace-top-offset)] lg:top-0 z-20 bg-white/95 backdrop-blur-sm border-b border-[#E2ECE8] px-4 md:px-6 py-3 md:py-3.5 md:min-h-[72px] flex flex-wrap items-center justify-between gap-3 shrink-0">
        <div className="flex flex-col gap-0.5 min-w-0">
          <h1 className="text-lg sm:text-xl md:text-[22px] lg:text-2xl font-bold tracking-tight text-[#0F172A] truncate">
            多版本简历管理与长期求职画像
          </h1>
          <span className="text-xs text-slate-500 truncate">
            管理多份定向简历，随时校对解析内容，并维护求职偏好与账户额度
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={fileInputRef}
            type="file"
            accept=".pdf,.docx"
            className="hidden"
            onChange={(e) => void handleUploadFile(e.target.files?.[0] ?? null)}
          />
          <Button
            variant="outline"
            size="sm"
            onClick={() => setPasteBoxOpen((v) => !v)}
            className="h-9 px-3.5"
          >
            <FileText className="h-3.5 w-3.5" />
            <span>粘贴文本</span>
          </Button>
          <Button
            size="sm"
            disabled={uploading}
            onClick={() => fileInputRef.current?.click()}
            className="h-9 px-4 active:scale-[0.98]"
          >
            <Upload className="h-3.5 w-3.5" />
            <span>{uploading ? "上传解析中..." : "上传新版本简历 (PDF / DOCX)"}</span>
          </Button>
        </div>
      </header>

      <div className="flex-1 min-h-0 px-4 py-4 sm:p-6 pb-[max(1.5rem,env(safe-area-inset-bottom))] lg:overflow-hidden max-w-[1320px] w-full mx-auto">
        {/* Mobile WebView hint + optional pasted text creator */}
        <div className="md:hidden mb-4 p-3 rounded-xl bg-amber-50/85 border border-amber-200/80 flex items-center justify-between gap-2.5 text-[11px] text-amber-900">
          <span className="leading-snug">
            手机内置浏览器不便选文件？点击上方「粘贴文本」快速体验，或复制链接至电脑端上传 PDF。
          </span>
          <button
            type="button"
            onClick={() => {
              void navigator.clipboard
                ?.writeText(window.location.href)
                .then(() =>
                  toast({
                    title: "已复制当前页面链接",
                    description: "粘贴到电脑浏览器打开即可上传 PDF 简历。",
                    variant: "success",
                  }),
                )
                .catch(() =>
                  toast({
                    title: "请手动复制浏览器地址栏链接",
                    variant: "warning",
                  }),
                );
            }}
            className="px-2.5 py-1.5 rounded-lg bg-white border border-amber-200 text-amber-900 font-semibold whitespace-nowrap shrink-0"
          >
            复制链接
          </button>
        </div>

        {pasteBoxOpen && (
          <div className="mb-4 rounded-2xl border border-emerald-200 bg-white p-4 flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-semibold text-slate-900">
                粘贴简历文本创建新版本（自动本地脱敏）
              </span>
              <button
                type="button"
                onClick={() => setPasteBoxOpen(false)}
                className="text-xs text-slate-400 hover:text-slate-700"
              >
                收起
              </button>
            </div>
            <Input
              value={pasteLabel}
              onChange={(e) => setPasteLabel(e.target.value)}
              placeholder="版本名称（可选，如：手机粘贴版）"
              className="text-base md:text-xs"
            />
            <Textarea
              value={pasteText}
              onChange={(e) => setPasteText(e.target.value)}
              rows={5}
              placeholder="粘贴教育背景、专业技能、实习或项目经历（至少 20 字）…"
              className="rounded-xl bg-[#F7F8FA] text-base md:text-xs"
            />
            <div className="flex items-center justify-end gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => setPasteBoxOpen(false)}
              >
                取消
              </Button>
              <Button
                size="sm"
                disabled={submittingPaste || pasteText.trim().length < 20}
                onClick={async () => {
                  setSubmittingPaste(true);
                  try {
                    const created = await api.uploadResumeText({
                      text: pasteText.trim(),
                      version_label: pasteLabel.trim() || "粘贴文本简历",
                    });
                    setPasteText("");
                    setPasteLabel("");
                    setPasteBoxOpen(false);
                    await onRefreshResumes();
                    await onSelectResume(created.id);
                    onMatchingDataChanged?.();
                    toast({
                      title: "已创建并激活新简历版本",
                      description: created.version_label ?? created.file_name,
                      variant: "success",
                    });
                  } catch (err) {
                    toast({
                      title: "创建失败",
                      description: err instanceof Error ? err.message : "请稍后重试",
                      variant: "error",
                    });
                  } finally {
                    setSubmittingPaste(false);
                  }
                }}
              >
                {submittingPaste ? "解析中…" : "解析并设为激活版本"}
              </Button>
            </div>
          </div>
        )}
        <div className="flex flex-col lg:grid lg:grid-cols-[minmax(0,1fr)_388px] lg:h-full lg:min-h-0 gap-5 items-start">
          {/* Left/Middle column: independent scroll on desktop */}
          <div className="w-full lg:h-full lg:min-h-0 lg:overflow-y-auto lg:overscroll-contain lg:pr-1.5 flex flex-col gap-5 min-w-0">
          {/* Multi-version resume list */}
          <section className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-3.5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-slate-900">
                  已保存的简历版本
                </h2>
                <span className="px-2 py-0.5 rounded-full bg-slate-100 text-[11px] text-slate-600">
                  共 {resumes.length} 份
                </span>
              </div>
              <span className="text-[11px] text-slate-500">
                当前激活版本将自动用于个性化推荐排序
              </span>
            </div>

            {resumes.length === 0 ? (
              <div className="rounded-xl border border-dashed border-slate-300 bg-[#F7F8FA] p-8 flex flex-col items-center gap-2 text-center">
                <span className="text-xs text-slate-600">尚未上传任何简历</span>
                <Button
                  size="sm"
                  onClick={() => fileInputRef.current?.click()}
                  className="mt-1"
                >
                  上传第一份简历
                </Button>
              </div>
            ) : (
              <div className="flex flex-col divide-y divide-[#E5E7EB] border border-[#E5E7EB] rounded-xl overflow-hidden">
                <AnimatePresence initial={false}>
                  {resumes.map((r, idx) => {
                    const isAct = r.id === activeResumeId;
                    const isRenaming = renamingId === r.id;
                    return (
                      <motion.div
                        key={r.id}
                        layout
                        initial={{ opacity: 0, y: 6 }}
                        animate={{ opacity: 1, y: 0 }}
                        exit={{ opacity: 0, height: 0 }}
                        transition={{ duration: 0.22 }}
                        className={cn(
                          "p-3.5 flex flex-wrap items-center justify-between gap-3 transition-colors",
                          isAct ? "bg-mint-50/45" : "bg-white hover:bg-[#F7F8FA]/60",
                        )}
                      >
                        <div className="flex items-center gap-3 min-w-0 flex-1">
                          <div
                            className={cn(
                              "w-9 h-9 rounded-lg font-bold text-xs flex items-center justify-center shrink-0",
                              isAct
                                ? "bg-amber-100 text-amber-900"
                                : "bg-slate-100 text-slate-700",
                            )}
                          >
                            R{idx + 1}
                          </div>
                          <div className="flex flex-col gap-1 min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-2">
                              {isRenaming ? (
                                <div className="flex items-center gap-1.5">
                                  <Input
                                    value={renameDraft}
                                    onChange={(e) => setRenameDraft(e.target.value)}
                                    onKeyDown={(e) => {
                                      if (e.key === "Enter") void handleConfirmRename(r.id);
                                      if (e.key === "Escape") setRenamingId(null);
                                    }}
                                    className="h-9 w-48 text-xs"
                                    autoFocus
                                  />
                                  <Button
                                    size="sm"
                                    className="h-9 px-2"
                                    onClick={() => void handleConfirmRename(r.id)}
                                  >
                                    <Check className="h-3 w-3" />
                                  </Button>
                                </div>
                              ) : (
                                <span className="text-sm font-semibold text-slate-900 truncate">
                                  {r.version_label || r.file_name}
                                </span>
                              )}
                              {isAct && (
                                <span className="px-2 py-0.5 rounded-full bg-mint-500 text-ink-900 text-[10px] font-bold">
                                  ★ 当前激活
                                </span>
                              )}
                              <span className="px-2 py-0.5 rounded-full bg-white border border-emerald-200/80 text-ink-800 text-[10px]">
                                已脱敏解析
                              </span>
                            </div>
                            <span className="text-[11px] text-slate-500 truncate">
                              文件：{r.file_name} · 提取技能 {r.skills_count} 项 · 上传于{" "}
                              {new Date(r.created_at).toLocaleDateString("zh-CN")}
                            </span>
                          </div>
                        </div>

                        <div className="flex items-center gap-2 shrink-0 text-xs">
                          {!isAct && (
                            <Button
                              variant="dark"
                              size="sm"
                              className="h-7 px-3 text-[11px] active:scale-[0.97]"
                              onClick={() => {
                                void onSelectResume(r.id).then(() =>
                                  toast({
                                    title: "已切换激活简历",
                                    description: `推荐工作台将使用「${r.version_label || r.file_name}」重算`,
                                    variant: "success",
                                  }),
                                );
                              }}
                            >
                              设为激活
                            </Button>
                          )}
                          <button
                            type="button"
                            disabled={reparsingId === r.id}
                            onClick={() => void handleReparseResume(r.id)}
                            className="h-7 px-2.5 rounded-lg border border-[#E5E7EB] bg-white hover:bg-mint-50/50 text-slate-700 inline-flex items-center gap-1 disabled:opacity-50"
                          >
                            <RefreshCw
                              className={cn(
                                "h-3 w-3",
                                reparsingId === r.id && "animate-spin",
                              )}
                            />
                            <span>重新解析</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => {
                              setRenamingId(r.id);
                              setRenameDraft(r.version_label || r.file_name);
                            }}
                            className="h-7 px-2.5 rounded-lg border border-[#E5E7EB] bg-white hover:bg-slate-50 text-slate-700 inline-flex items-center gap-1"
                          >
                            <Pencil className="h-3 w-3" />
                            <span>重命名</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => void handleDeleteResume(r)}
                            className="h-7 px-2.5 rounded-lg border border-red-200 bg-white hover:bg-red-50 text-red-600 inline-flex items-center gap-1"
                          >
                            <Trash2 className="h-3 w-3" />
                            <span>删除</span>
                          </button>
                        </div>
                      </motion.div>
                    );
                  })}
                </AnimatePresence>
              </div>
            )}
          </section>

          {/* Clean resume content review */}
          <section className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-4">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#E5E7EB] pb-3.5">
              <div className="flex flex-wrap items-center gap-2.5">
                <h2 className="text-sm font-semibold text-slate-900">
                  当前简历内容校对
                </h2>
                <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-mint-50 text-ink-800 text-[11px] font-semibold">
                  <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
                  出域脱敏保护：发送至 AI 分析时自动隐藏姓名与联系方式
                </span>
              </div>
              <div className="flex items-center gap-2">
                {detail && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={reparsingId === detail.id}
                    onClick={() => void handleReparseResume(detail.id)}
                    className="h-8 px-3 text-xs active:scale-[0.98]"
                  >
                    <RefreshCw
                      className={cn(
                        "h-3 w-3",
                        reparsingId === detail.id && "animate-spin",
                      )}
                    />
                    <span>
                      {reparsingId === detail.id ? "解析中..." : "重新解析"}
                    </span>
                  </Button>
                )}
                <Button
                  size="sm"
                  disabled={!detail || savingChunks}
                  onClick={() => void handleSaveChunks()}
                  className="h-8 px-3.5 text-xs active:scale-[0.98]"
                >
                  {savingChunks ? "保存中..." : "保存校对结果"}
                </Button>
              </div>
            </div>

            {loadingDetail ? (
              <div className="flex flex-col gap-3">
                <Skeleton className="h-20 rounded-xl" />
                <Skeleton className="h-20 rounded-xl" />
                <Skeleton className="h-24 rounded-xl" />
              </div>
            ) : detailFailed ? (
              <div role="alert" className="flex items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
                简历详情加载失败，请重试。
                <Button variant="outline" onClick={() => void loadActiveDetail(activeResumeId)}>重试</Button>
              </div>
            ) : !detail ? (
              <div className="p-8 text-center text-xs text-slate-500">
                请先上传并选择一份简历以校对解析内容
              </div>
            ) : (
              <div className="flex flex-col gap-3.5 text-xs">
                {SECTION_META.filter(
                  (sec) =>
                    sec.alwaysShow ||
                    Boolean((sectionDrafts[sec.key] ?? "").trim()) ||
                    expandedOptionalSections.has(sec.key) ||
                    editingSection === sec.key,
                ).map((sec) => {
                  const Icon = sec.icon;
                  const value = sectionDrafts[sec.key] ?? "";
                  const isEditing = editingSection === sec.key;
                  return (
                    <div
                      key={sec.key}
                      className="rounded-xl border border-[#E5E7EB] bg-[#F7F8FA] p-4 flex flex-col gap-2"
                    >
                      <div className="flex items-center justify-between">
                        <div className="flex items-center gap-2">
                          <span
                            className={cn(
                              "w-6 h-6 rounded-md border flex items-center justify-center shrink-0",
                              sec.badgeCls,
                            )}
                          >
                            <Icon className="h-3.5 w-3.5" />
                          </span>
                          <span className="font-semibold text-slate-800">
                            {sec.label}
                          </span>
                        </div>
                        <button
                          type="button"
                          onClick={() =>
                            setEditingSection(isEditing ? null : sec.key)
                          }
                          className="text-[11px] text-slate-500 hover:text-slate-900"
                        >
                          {isEditing ? "完成编辑" : "点击编辑"}
                        </button>
                      </div>

                      {isEditing ? (
                        <Textarea
                          value={value}
                          onChange={(e) =>
                            setSectionDrafts((prev) => ({
                              ...prev,
                              [sec.key]: e.target.value,
                            }))
                          }
                          rows={4}
                          placeholder={`请输入${sec.label}内容（每行一条要点）…`}
                          className="text-xs ml-8 w-[calc(100%-2rem)]"
                        />
                      ) : (
                        <div
                          role="button"
                          tabIndex={0}
                          onClick={() => setEditingSection(sec.key)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") setEditingSection(sec.key);
                          }}
                          className="pl-8 text-slate-700 leading-relaxed whitespace-pre-wrap cursor-text min-h-[20px]"
                        >
                          {value || (
                            <span className="text-slate-400">
                              暂未识别到{sec.label}内容，点击此处补充
                            </span>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}

                {SECTION_META.some(
                  (sec) =>
                    !sec.alwaysShow &&
                    !(sectionDrafts[sec.key] ?? "").trim() &&
                    !expandedOptionalSections.has(sec.key),
                ) && (
                  <div className="flex flex-wrap items-center gap-2 pt-1">
                    {SECTION_META.filter(
                      (sec) =>
                        !sec.alwaysShow &&
                        !(sectionDrafts[sec.key] ?? "").trim() &&
                        !expandedOptionalSections.has(sec.key),
                    ).map((sec) => (
                      <button
                        key={sec.key}
                        type="button"
                        onClick={() => {
                          setExpandedOptionalSections((prev) =>
                            new Set(prev).add(sec.key),
                          );
                          setEditingSection(sec.key);
                        }}
                        className="inline-flex items-center gap-1 px-3 py-1 rounded-full border border-dashed border-slate-300 bg-white text-[11px] text-slate-600 hover:bg-slate-50 transition-colors"
                      >
                        <Plus className="h-3 w-3" />
                        <span>补充{sec.label}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </section>

          {/* Extracted core skills card + AI resume diagnosis banner */}
          <section className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-4">
            <div className="flex items-center justify-between gap-2">
              <div className="flex flex-col gap-0.5">
                <h2 className="text-sm font-semibold text-slate-900">
                  已提取核心技能（{skills.length} 项）
                </h2>
                <span className="text-[11px] text-slate-500">
                  用于岗位关键词匹配与推荐排序，可随时微调
                </span>
              </div>
              <span className="px-2.5 py-0.5 rounded-full bg-slate-100 text-[11px] text-slate-600">
                自动识别 · 支持手动增删
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-2 text-xs">
              <AnimatePresence initial={false}>
                {skills.map((sk, idx) => (
                  <motion.span
                    key={sk}
                    layout
                    initial={{ scale: 0.75, opacity: 0 }}
                    animate={{ scale: 1, opacity: 1 }}
                    exit={{ scale: 0.7, opacity: 0 }}
                    transition={{ type: "spring", stiffness: 460, damping: 26 }}
                    className={cn(
                      "inline-flex items-center gap-1.5 px-3 py-1 rounded-full border font-medium",
                      idx % 2 === 0
                        ? "bg-mint-50 border-emerald-200 text-ink-800"
                        : "bg-cyan-50 border-cyan-200 text-cyan-900",
                    )}
                  >
                    <span>{sk}</span>
                    <button
                      type="button"
                      aria-label={`移除技能 ${sk}`}
                      onClick={() =>
                        void persistSkills(skills.filter((s) => s !== sk))
                      }
                      className="text-slate-500 hover:text-slate-900"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </motion.span>
                ))}
              </AnimatePresence>

              {addingSkill ? (
                <div className="inline-flex items-center gap-1.5">
                  <Input
                    value={newSkillText}
                    onChange={(e) => setNewSkillText(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") handleAddSkill();
                      if (e.key === "Escape") {
                        setAddingSkill(false);
                        setNewSkillText("");
                      }
                    }}
                    placeholder="输入技能名…"
                    className="h-9 w-32 text-xs rounded-full"
                    autoFocus
                  />
                  <Button
                    size="sm"
                    className="h-9 px-2.5 rounded-full text-[11px]"
                    onClick={handleAddSkill}
                  >
                    确定
                  </Button>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => setAddingSkill(true)}
                  className="inline-flex items-center gap-1 px-3 py-1 rounded-full border border-dashed border-slate-300 bg-white text-slate-600 hover:bg-slate-50 font-medium transition-colors"
                >
                  <Plus className="h-3 w-3" />
                  <span>添加技能</span>
                </button>
              )}
            </div>

            <div className="mint-sky-banner rounded-xl border border-emerald-200/70 px-4 py-3 flex flex-wrap items-center justify-between gap-3">
              <span className="text-xs font-medium text-ink-800 inline-flex items-center gap-1.5">
                <Sparkles className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
                AI 简历诊断：结合目标岗位池检查你的表达亮点与技能短板
              </span>
              <Button
                size="sm"
                onClick={() =>
                  onAskCopilot({
                    actionType: "skill_gap",
                    resumeId: activeResumeId,
                    prompt: "请结合我的当前简历和目标岗位池，帮我诊断表达亮点与最值得补齐的短板",
                    autoSend: true,
                  })
                }
                className="h-8 px-3.5 text-xs shrink-0 active:scale-[0.98]"
              >
                去问 AI 副驾驶 →
              </Button>
            </div>
          </section>
        </div>

          {/* Right column: independent scroll, compact natural height (no stretched empty void) */}
          <aside className="w-full lg:h-full lg:min-h-0 lg:overflow-y-auto lg:overscroll-contain lg:pr-1 flex flex-col gap-4 items-stretch">
          {/* Independent DeliveryContactCard (strictly localStorage) */}
          <section className="bg-white rounded-2xl border border-[#E5E7EB] p-4 flex flex-col gap-3">
            <div className="flex items-center justify-between border-b border-[#E5E7EB] pb-2.5">
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-slate-900">投递名片</h2>
                {contactSavedHint && (
                  <span className="text-[10px] text-emerald-600 font-medium">
                    已存本地
                  </span>
                )}
              </div>
              <button
                type="button"
                disabled={savingContact}
                onClick={() => void handleClearContact()}
                className="text-[11px] text-slate-400 hover:text-slate-700 disabled:opacity-50"
              >
                一键清空
              </button>
            </div>

            <div className="flex flex-col gap-2.5 text-xs">
              <div className="grid grid-cols-2 gap-2.5">
                <div className="flex flex-col gap-1">
                  <label className="text-slate-500">真实姓名</label>
                  <Input
                    value={contact.contact_name}
                    onChange={(e) =>
                      updateContactField("contact_name", e.target.value)
                    }
                    placeholder="用于邮件落款"
                    className="h-9 text-xs"
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <label className="text-slate-500">联系电话（选填）</label>
                  <Input
                    value={contact.contact_phone}
                    onChange={(e) =>
                      updateContactField("contact_phone", e.target.value)
                    }
                    placeholder="便于 HR 联系"
                    className="h-9 text-xs"
                  />
                </div>
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-slate-500">回信邮箱</label>
                <Input
                  value={contact.contact_email}
                  onChange={(e) =>
                    updateContactField("contact_email", e.target.value)
                  }
                  placeholder="example@university.edu.cn"
                  className="h-9 text-xs"
                />
              </div>

              <div className="flex items-center justify-between gap-2 pt-0.5">
                <p className="text-[11px] text-slate-400 leading-snug">
                  仅用于为你自动填充规范邮件标题与自荐信落款，绝不发送给第三方 AI 模型
                </p>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={savingContact}
                  onClick={() => void handleSaveContact()}
                  className="h-8 px-3 text-[11px] shrink-0"
                >
                  {savingContact ? "保存中…" : "保存名片"}
                </Button>
              </div>
            </div>
          </section>

          {/* Long-term job preferences form */}
          <section className="bg-white rounded-2xl border border-[#E5E7EB] p-4 flex flex-col gap-3">
            <div className="flex items-center justify-between border-b border-[#E5E7EB] pb-2.5">
              <h2 className="text-sm font-semibold text-slate-900">求职偏好设置</h2>
              <span className="text-[11px] text-slate-400">用于筛选与匹配度评估</span>
            </div>

            <div className="flex flex-col gap-2.5 text-xs">
              <div className="grid grid-cols-2 gap-2.5">
                <div className="flex flex-col gap-1">
                  <label className="text-slate-500">学历层次</label>
                  <select
                    value={educationLevel}
                    onChange={(e) => setEducationLevel(e.target.value)}
                    className="h-10 md:h-9 px-3 rounded-lg border border-hairline bg-[#F7F8FA] text-base md:text-xs font-medium text-slate-800 focus:outline-none focus:ring-2 focus:ring-mint-500/40"
                  >
                    {EDU_OPTIONS.map((edu) => (
                      <option key={edu} value={edu}>
                        {edu}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="flex flex-col gap-1">
                  <label className="text-slate-500">毕业届别</label>
                  <select
                    value={graduationCohort}
                    onChange={(e) => setGraduationCohort(e.target.value)}
                    className="h-10 md:h-9 px-3 rounded-lg border border-hairline bg-[#F7F8FA] text-base md:text-xs font-medium text-slate-800 focus:outline-none focus:ring-2 focus:ring-mint-500/40"
                  >
                    {COHORT_OPTIONS.map((c) => (
                      <option key={c} value={c}>
                        {c} 届
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-slate-500">期望岗位类型</label>
                <div className="flex flex-wrap gap-1.5">
                  {JOB_TYPE_OPTIONS.map((opt) => {
                    const active = targetJobTypes.includes(opt.value);
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() =>
                          setTargetJobTypes((prev) =>
                            prev.includes(opt.value)
                              ? prev.filter((x) => x !== opt.value)
                              : [...prev, opt.value],
                          )
                        }
                        className={cn(
                          "px-2.5 py-1 rounded-full border transition-all active:scale-[0.97]",
                          active
                            ? "bg-mint-50 border-mint-500 text-ink-900 font-medium"
                            : "bg-slate-100 border-transparent text-slate-600 hover:bg-slate-200/70",
                        )}
                      >
                        {active ? `✓ ${opt.label}` : opt.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-slate-500">目标城市</label>
                <div className="p-2 rounded-lg border border-[#E5E7EB] bg-[#F7F8FA] flex flex-wrap gap-1.5 items-center">
                  {targetCities.map((c) => (
                    <span
                      key={c}
                      className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-white border border-[#E5E7EB] text-slate-800"
                    >
                      {c}
                      <button
                        type="button"
                        onClick={() =>
                          setTargetCities((prev) => prev.filter((x) => x !== c))
                        }
                        className="text-slate-400 hover:text-slate-700"
                      >
                        <X className="h-2.5 w-2.5" />
                      </button>
                    </span>
                  ))}
                  <input
                    value={cityInput}
                    onChange={(e) => setCityInput(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && cityInput.trim()) {
                        e.preventDefault();
                        const next = cityInput.trim();
                        if (!targetCities.includes(next)) {
                          setTargetCities((prev) => [...prev, next]);
                        }
                        setCityInput("");
                      }
                    }}
                    placeholder="添加城市回车…"
                    className="bg-transparent text-xs outline-none w-24 placeholder:text-slate-400"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2.5">
                <div className="flex flex-col gap-1">
                  <label className="text-slate-500">可用实习月数</label>
                  <Input
                    type="number"
                    min={0}
                    max={36}
                    value={availableMonths}
                    onChange={(e) => setAvailableMonths(e.target.value)}
                    placeholder="如 3"
                    className="h-9 text-xs bg-[#F7F8FA]"
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <label className="text-slate-500">期望最低月薪</label>
                  <Input
                    type="number"
                    min={0}
                    value={expectedSalaryMin}
                    onChange={(e) => setExpectedSalaryMin(e.target.value)}
                    placeholder="如 4000"
                    className="h-9 text-xs bg-[#F7F8FA]"
                  />
                </div>
              </div>

              <Button
                variant="dark"
                disabled={savingProfile}
                onClick={() => void handleSaveProfile()}
                className="mt-0.5 h-9 text-xs active:scale-[0.98]"
              >
                {savingProfile ? "保存中..." : "保存偏好设置"}
              </Button>
            </div>
          </section>

          {/* Account quota card (compact, h-auto, no stretched void) */}
          <section className="bg-white rounded-2xl border border-[#E5E7EB] p-4 flex flex-col gap-3 h-auto">
            <div className="flex flex-col gap-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-slate-900">
                  账户方案与 AI 额度
                </h2>
                <span className="px-2.5 py-0.5 rounded-full bg-mint-50 text-ink-800 text-[11px] font-bold">
                  {isUnlimited
                    ? "管理员"
                    : profile?.plan_tier === "pro"
                      ? "专业版"
                      : "免费版"}
                </span>
              </div>

              {isUnlimited ? (
                <div className="p-4 rounded-xl mint-gradient border border-emerald-200/80 flex flex-col gap-1">
                  <span className="text-sm font-bold text-ink-900">
                    管理员 · 无限额度
                  </span>
                  <span className="text-[11px] text-ink-800/85">
                    当前账号拥有全部 AI 副驾驶功能与每日对话的无限使用权限，不会扣除点数。
                  </span>
                </div>
              ) : (
                <>
                  <div className="grid grid-cols-2 gap-2.5 text-xs">
                    <div className="p-3 rounded-xl bg-[#F7F8FA] border border-[#E5E7EB] flex flex-col gap-1">
                      <span className="text-[11px] text-slate-500">当前可用点数</span>
                      <span className="text-xl font-bold text-ink-900">{credits}</span>
                    </div>
                    <div className="p-3 rounded-xl bg-[#F7F8FA] border border-[#E5E7EB] flex flex-col gap-1">
                      <span className="text-[11px] text-slate-500">今日免费高级体验</span>
                      <span className="text-xl font-bold text-slate-900">
                        {freeDailyRemaining}{" "}
                        <span className="text-xs font-normal text-slate-400">/ 1</span>
                      </span>
                    </div>
                  </div>

                  <div className="px-3 py-2 rounded-xl bg-mint-50/55 border border-emerald-200/70 text-[11px] text-ink-800 flex items-center justify-between gap-2">
                    <span>
                      今日免费基础对话：剩余{" "}
                      <strong className="font-bold">{freeDailyBasicRemaining}</strong> /{" "}
                      {freeDailyBasicLimit} 次
                    </span>
                    <span className="text-slate-500 shrink-0">超出后 1 点/次</span>
                  </div>
                </>
              )}
            </div>

            {!isUnlimited && (
              <div className="text-[11px] text-slate-500 leading-relaxed pt-2 border-t border-[#E5E7EB]/70">
                今日免费基础对话与高级体验次日 00:00（北京时间）刷新，不累计；基础对话超出后自动按 1 点/次继续。模拟追问每场 3 轮共扣 1 点（首次作答时扣减）。通过「分享真实面试题（+2 点/条）」或「提交被采纳的功能建议（+5 点）」可免费补充可用点数。
              </div>
            )}
          </section>
          </aside>
        </div>
      </div>
    </div>
  );
}
