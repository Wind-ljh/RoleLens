import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import {
  Check,
  FileText,
  ShieldCheck,
  Sparkles,
  Upload,
  X,
} from "lucide-react";

import type { ResumeDetail, UserProfile } from "@/types/api";
import { api } from "@/lib/api";
import { onboardingSlideVariants, EASE_OUT_EXPO } from "@/lib/motion";
import { markOnboardingDone } from "@/lib/storage";
import { BrandLogo } from "@/components/BrandLogo";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

const CATEGORY_PRESETS = [
  "技术研发",
  "产品与设计",
  "运营与市场",
  "金融与财会",
  "法务、人力与职能",
  "工程与制造",
  "教育与科研",
  "医药与生物",
  "传媒与内容",
  "综合管培与公共服务",
];
const CITY_PRESETS = ["重庆", "成都", "北京", "上海", "深圳", "杭州"];
const JOB_TYPE_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "intern", label: "实习（日常 / 暑期）" },
  { value: "fulltime", label: "校招全职" },
  { value: "parttime", label: "兼职 / 项目制" },
  { value: "remote", label: "可远程" },
];
const EDU_OPTIONS = ["本科", "硕士", "博士", "大专"];
const COHORT_OPTIONS = ["2025", "2026", "2027", "2028", "2029"];
const MONTHS_OPTIONS = [1, 2, 3, 4, 6];

const SCAN_STAGES = [
  "分段解析",
  "本地隐私脱敏",
  "智能匹配排序",
  "原文依据定位",
];

const MAX_FILE_BYTES = 10 * 1024 * 1024;

export interface OnboardingFlowProps {
  profile: UserProfile | null;
  onProfileUpdated: (next: UserProfile) => void;
  onResumeUploaded: (resume: ResumeDetail) => void;
}

export function OnboardingFlow({
  profile,
  onProfileUpdated,
  onResumeUploaded,
}: OnboardingFlowProps) {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { toast } = useToast();
  const reduced = useReducedMotion();

  const initialStep = searchParams.get("step") === "2" ? 2 : 1;
  const [step, setStep] = useState<1 | 2 | 3>(initialStep);
  const [direction, setDirection] = useState(1);

  // Step 1 form state — zero CS bias default (empty unless user already saved preferences)
  const [categories, setCategories] = useState<string[]>(
    profile?.target_categories?.length ? profile.target_categories : [],
  );
  const [customCategory, setCustomCategory] = useState("");
  const initialJobTypes = profile?.target_job_types?.length
    ? profile.target_job_types
    : ["intern", "remote"];
  const [jobTypes, setJobTypes] = useState<string[]>(initialJobTypes);
  const isInternSelected = jobTypes.includes("intern");
  const [cities, setCities] = useState<string[]>(
    profile?.target_cities?.length ? profile.target_cities : ["重庆", "成都"],
  );
  const [customCity, setCustomCity] = useState("");
  const [educationLevel, setEducationLevel] = useState(profile?.education_level ?? "本科");
  const [graduationCohort, setGraduationCohort] = useState(profile?.graduation_cohort ?? "2027");
  const [availableMonths, setAvailableMonths] = useState<number | null>(
    initialJobTypes.includes("intern") ? (profile?.available_months ?? 3) : null,
  );
  const [savingPrefs, setSavingPrefs] = useState(false);

  // Step 2 upload state (file upload OR mobile-friendly pasted text)
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [resumeInputMode, setResumeInputMode] = useState<"file" | "text">("file");
  const [pastedText, setPastedText] = useState("");
  const [versionLabel, setVersionLabel] = useState("");
  const [isDragging, setIsDragging] = useState(false);

  // Step 3 scanning state
  const [activeStageIdx, setActiveStageIdx] = useState(0);
  const [scanProgress, setScanProgress] = useState(18);
  const [uploadError, setUploadError] = useState<string | null>(null);

  const toggleItem = (
    list: string[],
    value: string,
    setter: (next: string[]) => void,
  ) => {
    setter(list.includes(value) ? list.filter((i) => i !== value) : [...list, value]);
  };

  const toggleJobType = (value: string) => {
    const next = jobTypes.includes(value)
      ? jobTypes.filter((item) => item !== value)
      : [...jobTypes, value];
    setJobTypes(next);
    if (!next.includes("intern")) {
      setAvailableMonths(null);
    } else if (availableMonths === null) {
      setAvailableMonths(3);
    }
  };

  const addCustomTag = (
    raw: string,
    list: string[],
    setter: (next: string[]) => void,
    clear: (v: string) => void,
  ) => {
    const cleaned = raw.trim();
    if (!cleaned) return;
    if (!list.includes(cleaned)) setter([...list, cleaned]);
    clear("");
  };

  const handleSkip = async () => {
    setSavingPrefs(true);
    try {
      const updated = await api.completeOnboarding();
      onProfileUpdated(updated);
    } catch {
      // Non-blocking fallback
    } finally {
      setSavingPrefs(false);
      markOnboardingDone();
      navigate("/");
    }
  };

  const handleNextStep1 = async () => {
    setSavingPrefs(true);
    try {
      const updated = await api.patchProfile({
        education_level: educationLevel,
        graduation_cohort: graduationCohort,
        target_categories: categories,
        target_job_types: jobTypes,
        target_cities: cities,
        available_months: isInternSelected ? (availableMonths ?? 3) : null,
      });
      onProfileUpdated(updated);
    } catch {
      toast({
        title: "偏好已暂存于本地",
        description: "暂未连接后端服务，可继续上传简历或先浏览岗位。",
        variant: "warning",
      });
    } finally {
      setSavingPrefs(false);
      setDirection(1);
      setStep(2);
    }
  };

  const validateAndPickFile = (file: File | null) => {
    if (!file) return;
    const lower = file.name.toLowerCase();
    if (!lower.endsWith(".pdf") && !lower.endsWith(".docx")) {
      toast({
        title: "暂不支持该文件格式",
        description: "请上传 PDF 或 DOCX 格式的简历文件。",
        variant: "error",
      });
      return;
    }
    if (file.size > MAX_FILE_BYTES) {
      toast({
        title: "文件大小超过 10MB",
        description: "请压缩简历文件后重试。",
        variant: "error",
      });
      return;
    }
    setSelectedFile(file);
    if (!versionLabel.trim()) {
      setVersionLabel(file.name.replace(/\.(pdf|docx)$/i, "").slice(0, 60));
    }
  };

  const handleStartMatching = async () => {
    if (resumeInputMode === "file" && !selectedFile) {
      toast({
        title: "请先选择简历文件",
        description: "支持拖拽或点击上传 PDF / DOCX 文件，也可切换为「粘贴简历文本」。",
        variant: "warning",
      });
      return;
    }
    if (resumeInputMode === "text" && pastedText.trim().length < 20) {
      toast({
        title: "请先粘贴简历正文",
        description: "请至少输入 20 个字符（如教育背景、技能或项目经历）。",
        variant: "warning",
      });
      return;
    }
    setUploadError(null);
    setActiveStageIdx(0);
    setScanProgress(16);
    setDirection(1);
    setStep(3);

    const startedAt = performance.now();
    try {
      const uploaded =
        resumeInputMode === "text"
          ? await api.uploadResumeText({
              text: pastedText.trim(),
              graduation_cohort: graduationCohort,
              version_label: versionLabel.trim() || "手机端粘贴版",
            })
          : await api.uploadResume(selectedFile!, {
              graduation_cohort: graduationCohort,
              version_label: versionLabel.trim() || undefined,
            });
      onResumeUploaded(uploaded);

      const elapsed = performance.now() - startedAt;
      const minDwell = reduced ? 300 : 2100;
      if (elapsed < minDwell) {
        await new Promise((r) => window.setTimeout(r, minDwell - elapsed));
      }
      setActiveStageIdx(SCAN_STAGES.length);
      setScanProgress(100);
      try {
        const updatedProfile = await api.completeOnboarding({
          education_level: educationLevel,
          graduation_cohort: graduationCohort,
          target_categories: categories,
          target_job_types: jobTypes,
          target_cities: cities,
          available_months: isInternSelected ? (availableMonths ?? 3) : null,
        });
        onProfileUpdated(updatedProfile);
      } catch {
        // Non-blocking
      }
      await new Promise((r) => window.setTimeout(r, reduced ? 100 : 380));
      markOnboardingDone();
      toast({
        title: "简历解析完成，已为你生成推荐列表",
        description: `当前激活版本：${uploaded.version_label ?? uploaded.file_name}`,
        variant: "success",
      });
      navigate("/");
    } catch (err) {
      const msg = err instanceof Error ? err.message : "上传失败，请稍后重试";
      setUploadError(msg);
      toast({
        title: "简历解析失败",
        description: msg,
        variant: "error",
      });
    }
  };

  // Drive sequential visual progress ticks while on Step 3
  useEffect(() => {
    if (step !== 3 || uploadError) return;
    const timers = [
      window.setTimeout(() => {
        setActiveStageIdx((p) => Math.max(p, 1));
        setScanProgress((p) => Math.max(p, 42));
      }, 450),
      window.setTimeout(() => {
        setActiveStageIdx((p) => Math.max(p, 2));
        setScanProgress((p) => Math.max(p, 70));
      }, 1050),
      window.setTimeout(() => {
        setActiveStageIdx((p) => Math.max(p, 3));
        setScanProgress((p) => Math.max(p, 92));
      }, 1650),
    ];
    return () => timers.forEach((t) => window.clearTimeout(t));
  }, [step, uploadError]);

  return (
    <div className="min-h-[100dvh] w-full bg-[#F7F8FA] flex items-center justify-center p-0 sm:p-4 md:p-6">
      <div className="w-full max-w-[1280px] min-h-[100dvh] sm:min-h-[720px] bg-white rounded-none sm:rounded-2xl border-0 sm:border border-[#E5E7EB] overflow-hidden flex flex-col">
        <AnimatePresence mode="wait" custom={direction}>
          {step === 1 && (
            <motion.section
              key="step-1"
              custom={direction}
              variants={onboardingSlideVariants}
              initial="enter"
              animate="center"
              exit="exit"
              className="flex-1 flex flex-col lg:flex-row"
            >
              {/* Left mint-cyan gradient brand panel */}
              <div className="lg:w-[46%] mint-gradient p-5 sm:p-10 lg:p-14 flex flex-col justify-between border-b lg:border-b-0 lg:border-r border-[#E5E7EB] gap-4 lg:gap-8">
                <div className="flex items-center gap-3">
                  <BrandLogo size="md" className="w-10 h-10 shrink-0 object-contain" />
                  <div className="flex flex-col justify-center">
                    <div className="flex items-center gap-2 leading-none">
                      <img
                        src="/brand-wordmark.png?v=1"
                        alt="职镜"
                        className="h-7 w-auto object-contain shrink-0 select-none"
                      />
                      <span className="font-['Space_Grotesk','Inter',system-ui,sans-serif] text-[15px] leading-tight font-bold tracking-[0.04em] select-none">
                        <span className="text-[#0F172A]">Role</span>
                        <span className="text-[#059669]">Lens</span>
                      </span>
                    </div>
                    <span className="text-xs text-slate-600 mt-1">
                      照见简历与岗位的真实匹配
                    </span>
                  </div>
                </div>

                <div className="flex flex-col gap-4 max-w-md">
                  <span className="inline-flex w-fit items-center px-3 py-1 rounded-full bg-white/80 border border-emerald-200 text-xs font-medium text-[#063D32]">
                    第 1 步 / 共 3 步 · 长期求职画像
                  </span>
                  <h1 className="text-2xl lg:text-3xl font-bold leading-snug text-[#031A16]">
                    开始吧，你期待怎样的下一份实习或校招机会？
                  </h1>
                  <p className="text-sm leading-relaxed text-slate-600">
                    结合你的方向偏好、期望城市与毕业届别，为你定位真正契合、且附带原文依据的优质岗位。
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-5 text-xs text-slate-600">
                  <span>✓ 高校官方与公开源实时聚合</span>
                  <span>✓ 学历与届别自动核对</span>
                </div>
              </div>

              {/* Right clean white preference form */}
              <div className="flex-1 bg-white p-5 sm:p-8 lg:p-12 pb-[max(1.5rem,env(safe-area-inset-bottom))] flex flex-col justify-between gap-6">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2 text-xs text-slate-400">
                    <span className="w-6 h-1.5 rounded-full bg-[#00E599]" />
                    <span className="w-6 h-1.5 rounded-full bg-slate-200" />
                    <span className="w-6 h-1.5 rounded-full bg-slate-200" />
                    <span className="ml-1">第 1 步</span>
                  </div>
                  <button
                    type="button"
                    onClick={handleSkip}
                    className="text-xs text-slate-500 hover:text-slate-800 px-3 py-1.5 rounded-lg border border-transparent hover:border-[#E5E7EB] transition-colors"
                  >
                    跳过，先逛岗位 →
                  </button>
                </div>

                <div className="flex flex-col gap-5 max-w-lg mx-auto w-full">
                  {/* Categories */}
                  <div className="flex flex-col gap-2">
                    <label className="text-xs font-semibold text-slate-800">
                      <span className="text-rose-500">*</span> 工作职能
                    </label>
                    <div className="flex flex-wrap gap-2">
                      {Array.from(new Set([...CATEGORY_PRESETS, ...categories])).map((cat) => {
                        const active = categories.includes(cat);
                        return (
                          <button
                            key={cat}
                            type="button"
                            onClick={() => toggleItem(categories, cat, setCategories)}
                            className={cn(
                              "inline-flex items-center gap-1 px-3 py-1 rounded-full border text-xs transition-all active:scale-[0.97]",
                              active
                                ? "bg-mint-50 border-mint-500/60 text-ink-900 font-medium"
                                : "bg-[#F7F8FA] border-hairline text-slate-600 hover:bg-slate-100",
                            )}
                          >
                            <span>{active ? cat : `+ ${cat}`}</span>
                            {active && <X className="h-3 w-3 text-slate-500" />}
                          </button>
                        );
                      })}
                    </div>
                    <div className="flex gap-2">
                      <Input
                        value={customCategory}
                        onChange={(e) => setCustomCategory(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter") {
                            e.preventDefault();
                            addCustomTag(customCategory, categories, setCategories, setCustomCategory);
                          }
                        }}
                        placeholder="添加其他职能方向，回车确认…"
                        className="bg-[#F7F8FA] text-xs"
                      />
                    </div>
                  </div>

                  {/* Job types 2x2 */}
                  <div className="flex flex-col gap-2">
                    <label className="text-xs font-semibold text-slate-800">
                      <span className="text-rose-500">*</span> 岗位类型
                    </label>
                    <div className="grid grid-cols-2 gap-2.5">
                      {JOB_TYPE_OPTIONS.map((opt) => {
                        const active = jobTypes.includes(opt.value);
                        return (
                          <button
                            key={opt.value}
                            type="button"
                            onClick={() => toggleJobType(opt.value)}
                            className={cn(
                              "h-11 px-3.5 rounded-lg border flex items-center gap-2.5 text-xs transition-all active:scale-[0.98]",
                              active
                                ? "border-mint-500 bg-mint-50/70 text-ink-900 font-medium"
                                : "border-hairline bg-[#F7F8FA] text-slate-700 hover:bg-slate-100",
                            )}
                          >
                            <span
                              className={cn(
                                "w-4 h-4 rounded flex items-center justify-center shrink-0 transition-colors",
                                active
                                  ? "bg-mint-500 text-ink-900"
                                  : "border border-slate-300 bg-white",
                              )}
                            >
                              {active && <Check className="h-3 w-3 stroke-[3]" />}
                            </span>
                            <span>{opt.label}</span>
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {/* Target cities */}
                  <div className="flex flex-col gap-2">
                    <label className="text-xs font-semibold text-slate-800">
                      期望城市
                    </label>
                    <div className="flex flex-wrap gap-2">
                      {Array.from(new Set([...CITY_PRESETS, ...cities])).map((city) => {
                        const active = cities.includes(city);
                        return (
                          <button
                            key={city}
                            type="button"
                            onClick={() => toggleItem(cities, city, setCities)}
                            className={cn(
                              "inline-flex items-center gap-1 px-3 py-1 rounded-full border text-xs transition-all active:scale-[0.97]",
                              active
                                ? "bg-mint-50 border-mint-500/60 text-ink-900 font-medium"
                                : "bg-[#F7F8FA] border-hairline text-slate-600 hover:bg-slate-100",
                            )}
                          >
                            <span>{city}</span>
                            {active && <X className="h-3 w-3 text-slate-500" />}
                          </button>
                        );
                      })}
                    </div>
                    <Input
                      value={customCity}
                      onChange={(e) => setCustomCity(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          addCustomTag(customCity, cities, setCities, setCustomCity);
                        }
                      }}
                      placeholder="输入其他城市名称，回车添加…"
                      className="bg-[#F7F8FA] text-xs"
                    />
                  </div>

                  {/* Hard qualification baseline */}
                  <div className="flex flex-col gap-2">
                    <label className="text-xs font-semibold text-slate-800">
                      学历与毕业届别（用于自动核对基本条件）
                    </label>
                    <div
                      className={cn(
                        "grid grid-cols-1 gap-2.5",
                        isInternSelected ? "sm:grid-cols-3" : "sm:grid-cols-2",
                      )}
                    >
                      <select
                        value={educationLevel}
                        onChange={(e) => setEducationLevel(e.target.value)}
                        aria-label="当前学历"
                        className="h-11 sm:h-10 px-3 rounded-lg border border-hairline bg-[#F7F8FA] text-base md:text-xs font-medium text-slate-800 focus:outline-none focus:ring-2 focus:ring-mint-500/40"
                      >
                        {EDU_OPTIONS.map((edu) => (
                          <option key={edu} value={edu}>
                            学历：{edu}
                          </option>
                        ))}
                      </select>
                      <select
                        value={graduationCohort}
                        onChange={(e) => setGraduationCohort(e.target.value)}
                        aria-label="毕业届别"
                        className="h-11 sm:h-10 px-3 rounded-lg border border-hairline bg-[#F7F8FA] text-base md:text-xs font-medium text-slate-800 focus:outline-none focus:ring-2 focus:ring-mint-500/40"
                      >
                        {COHORT_OPTIONS.map((c) => (
                          <option key={c} value={c}>
                            {c} 届
                          </option>
                        ))}
                      </select>
                      {isInternSelected && (
                        <select
                          value={String(availableMonths ?? 3)}
                          onChange={(e) => setAvailableMonths(Number(e.target.value))}
                          aria-label="可实习月数"
                          className="h-11 sm:h-10 px-3 rounded-lg border border-hairline bg-[#F7F8FA] text-base md:text-xs font-medium text-slate-800 focus:outline-none focus:ring-2 focus:ring-mint-500/40"
                        >
                          {MONTHS_OPTIONS.map((m) => (
                            <option key={m} value={String(m)}>
                              可实习 {m} 个月
                            </option>
                          ))}
                        </select>
                      )}
                    </div>
                  </div>
                </div>

                <div className="flex justify-center">
                  <Button
                    variant="dark"
                    size="pill"
                    disabled={savingPrefs}
                    onClick={handleNextStep1}
                    className="px-10 active:scale-[0.98]"
                  >
                    {savingPrefs ? "保存中..." : "下一步"}
                  </Button>
                </div>
              </div>
            </motion.section>
          )}

          {step === 2 && (
            <motion.section
              key="step-2"
              custom={direction}
              variants={onboardingSlideVariants}
              initial="enter"
              animate="center"
              exit="exit"
              className="flex-1 flex flex-col lg:flex-row"
            >
              <div className="lg:w-[46%] mint-gradient p-5 sm:p-10 lg:p-14 flex flex-col justify-between border-b lg:border-b-0 lg:border-r border-[#E5E7EB] gap-4 lg:gap-8">
                <div className="flex items-center gap-3">
                  <BrandLogo size="md" className="w-10 h-10 shrink-0 object-contain" />
                  <div className="flex flex-col justify-center">
                    <div className="flex items-center gap-2 leading-none">
                      <img
                        src="/brand-wordmark.png?v=1"
                        alt="职镜"
                        className="h-7 w-auto object-contain shrink-0 select-none"
                      />
                      <span className="font-['Space_Grotesk','Inter',system-ui,sans-serif] text-[15px] leading-tight font-bold tracking-[0.04em] select-none">
                        <span className="text-[#0F172A]">Role</span>
                        <span className="text-[#059669]">Lens</span>
                      </span>
                    </div>
                    <span className="text-xs text-slate-600 mt-1">
                      照见简历与岗位的真实匹配
                    </span>
                  </div>
                </div>

                <div className="flex flex-col gap-4 max-w-md">
                  <span className="inline-flex w-fit items-center px-3 py-1 rounded-full bg-white/80 border border-emerald-200 text-xs font-medium text-[#063D32]">
                    第 2 步 / 共 3 步 · 上传简历
                  </span>
                  <h2 className="text-2xl lg:text-3xl font-bold leading-snug text-[#031A16]">
                    最后一步，上传你的简历，生成可解释的双端匹配推荐。
                  </h2>
                  <p className="text-sm leading-relaxed text-slate-600">
                    支持保存多份定向简历版本（如“AI 实习版”“后端通用版”），右上角随时切换并即时重新排序。
                  </p>
                </div>

                <div className="flex items-center gap-2 text-xs text-slate-600">
                  <ShieldCheck className="h-4 w-4 text-emerald-700 shrink-0" />
                  <span>姓名、手机号、邮箱与住址会在本地自动隐藏</span>
                </div>
              </div>

              <div className="flex-1 bg-white p-5 sm:p-8 lg:p-12 pb-[max(1.5rem,env(safe-area-inset-bottom))] flex flex-col justify-between gap-6">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2 text-xs text-slate-400">
                    <span className="w-6 h-1.5 rounded-full bg-[#00E599]" />
                    <span className="w-6 h-1.5 rounded-full bg-[#00E599]" />
                    <span className="w-6 h-1.5 rounded-full bg-slate-200" />
                    <span className="ml-1">第 2 步</span>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => {
                        setDirection(-1);
                        setStep(1);
                      }}
                      className="text-xs text-slate-500 hover:text-slate-900 px-3 py-1.5 rounded-lg"
                    >
                      返回上一步
                    </button>
                    <button
                      type="button"
                      onClick={handleSkip}
                      className="text-xs text-slate-400 hover:text-slate-700 px-2 py-1.5"
                    >
                      跳过
                    </button>
                  </div>
                </div>

                <div className="flex flex-col items-center gap-5 max-w-md mx-auto w-full">
                  <div className="w-20 h-20 rounded-full bg-[#F7F8FA] border border-[#E5E7EB] flex items-center justify-center">
                    <Upload className="h-8 w-8 text-slate-800" />
                  </div>

                  {/* Mode switcher: File Upload vs Paste Text (mobile WebView friendly) */}
                  <div className="w-full grid grid-cols-2 p-1 rounded-xl bg-[#F7F8FA] border border-[#E5E7EB] text-xs font-medium">
                    <button
                      type="button"
                      onClick={() => setResumeInputMode("file")}
                      className={cn(
                        "h-9 rounded-lg transition-colors",
                        resumeInputMode === "file"
                          ? "bg-white text-slate-900 font-semibold shadow-xs"
                          : "text-slate-500 hover:text-slate-800",
                      )}
                    >
                      上传 PDF / DOCX
                    </button>
                    <button
                      type="button"
                      onClick={() => setResumeInputMode("text")}
                      className={cn(
                        "h-9 rounded-lg transition-colors",
                        resumeInputMode === "text"
                          ? "bg-white text-slate-900 font-semibold shadow-xs"
                          : "text-slate-500 hover:text-slate-800",
                      )}
                    >
                      粘贴简历文本
                    </button>
                  </div>

                  {resumeInputMode === "file" ? (
                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => fileInputRef.current?.click()}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          fileInputRef.current?.click();
                        }
                      }}
                      onDragOver={(e) => {
                        e.preventDefault();
                        setIsDragging(true);
                      }}
                      onDragLeave={() => setIsDragging(false)}
                      onDrop={(e) => {
                        e.preventDefault();
                        setIsDragging(false);
                        validateAndPickFile(e.dataTransfer.files?.[0] ?? null);
                      }}
                      className={cn(
                        "w-full p-6 rounded-xl border-2 border-dashed flex flex-col items-center gap-2.5 cursor-pointer transition-all",
                        isDragging
                          ? "border-mint-500 bg-mint-50 scale-[1.01]"
                          : selectedFile
                            ? "border-emerald-300 bg-mint-50/40"
                            : "border-slate-300 bg-[#F7F8FA]/60 hover:border-mint-500/70 hover:bg-mint-50/30",
                      )}
                    >
                      <input
                        ref={fileInputRef}
                        type="file"
                        accept=".pdf,.docx"
                        className="hidden"
                        onChange={(e) => validateAndPickFile(e.target.files?.[0] ?? null)}
                      />
                      {selectedFile ? (
                        <div className="flex flex-col items-center gap-1.5 text-center">
                          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-white border border-emerald-200 text-xs font-semibold text-ink-800">
                            <FileText className="h-3.5 w-3.5 text-emerald-600" />
                            <span className="max-w-[260px] truncate">{selectedFile.name}</span>
                          </span>
                          <span className="text-[11px] text-slate-500">
                            {(selectedFile.size / 1024).toFixed(0)} KB · 点击可更换文件
                          </span>
                        </div>
                      ) : (
                        <>
                          <span className="px-5 py-2 rounded-full bg-white border border-hairline text-xs font-semibold text-slate-800">
                            点击或拖拽上传您的简历
                          </span>
                          <span className="text-xs text-slate-500">
                            支持 PDF 或 DOCX 格式，大小不超过 10MB
                          </span>
                        </>
                      )}
                    </div>
                  ) : (
                    <div className="w-full flex flex-col gap-1.5">
                      <textarea
                        value={pastedText}
                        onChange={(e) => setPastedText(e.target.value)}
                        rows={7}
                        placeholder="直接粘贴简历文字内容（教育背景、核心技能、实习或项目经历），至少 20 字…"
                        className="w-full rounded-xl border border-[#E5E7EB] bg-[#F7F8FA] px-3.5 py-2.5 text-base md:text-xs text-slate-900 leading-relaxed placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-mint-500/40 focus:border-mint-500"
                      />
                      <span className="text-[11px] text-slate-400 text-right">
                        已输入 {pastedText.trim().length} 字
                      </span>
                    </div>
                  )}

                  {/* Mobile WebView friendly fallback tip */}
                  <div className="md:hidden w-full p-3 rounded-xl bg-amber-50/80 border border-amber-200/80 flex items-center justify-between gap-2.5 text-[11px] text-amber-900">
                    <span className="leading-snug">
                      手机内置浏览器不便选文件？可切换到「粘贴简历文本」快速体验，或复制链接至电脑端上传 PDF。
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

                  <div className="w-full flex flex-col gap-1">
                    <label className="text-xs font-medium text-slate-600">
                      简历版本命名（可选）
                    </label>
                    <Input
                      value={versionLabel}
                      onChange={(e) => setVersionLabel(e.target.value)}
                      placeholder="例如：AI Agent 实习版 v2"
                      className="text-xs"
                    />
                  </div>

                  <div className="w-full p-4 rounded-xl bg-mint-50 border border-mint-500/30 flex flex-col gap-1">
                    <span className="text-xs font-semibold text-ink-800 flex items-center gap-1.5">
                      <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
                      本地隐私脱敏保护
                    </span>
                    <p className="text-xs leading-relaxed text-ink-800/85">
                      发送到智能分析模型前，系统会在本地自动隐藏姓名、手机号、邮箱、身份证号及精确住址，仅保留教育、技能与项目经历用于匹配推荐。
                    </p>
                  </div>
                </div>

                <div className="flex justify-center">
                  <Button
                    size="pill"
                    onClick={handleStartMatching}
                    className="px-10 active:scale-[0.98]"
                  >
                    开始匹配
                  </Button>
                </div>
              </div>
            </motion.section>
          )}

          {step === 3 && (
            <motion.section
              key="step-3"
              custom={direction}
              variants={onboardingSlideVariants}
              initial="enter"
              animate="center"
              exit="exit"
              className="flex-1 bg-white py-10 px-6 lg:px-14 flex flex-col items-center justify-center gap-7"
            >
              {/* Top progress + sequential checkmark pills */}
              <div className="w-full max-w-2xl flex flex-col items-center gap-4">
                <div className="w-12 h-12 rounded-xl bg-[#F7F8FA] border border-[#E5E7EB] flex items-center justify-center">
                  <FileText className="h-6 w-6 text-ink-900" />
                </div>

                <div className="w-full h-2 rounded-full bg-slate-100 overflow-hidden">
                  <motion.div
                    className="h-full rounded-full bg-[#00E599]"
                    initial={{ width: "8%" }}
                    animate={{ width: `${scanProgress}%` }}
                    transition={{ duration: 0.45, ease: EASE_OUT_EXPO }}
                  />
                </div>

                <div className="flex flex-wrap items-center justify-center gap-2 text-xs">
                  {SCAN_STAGES.map((stage, idx) => {
                    const done = idx < activeStageIdx;
                    const current = idx === activeStageIdx;
                    return (
                      <div key={stage} className="flex items-center gap-2">
                        <span
                          className={cn(
                            "px-3 py-1 rounded-full transition-colors inline-flex items-center gap-1",
                            done && "bg-mint-50 text-ink-800 font-medium",
                            current && "bg-mint-500 text-ink-900 font-semibold",
                            !done && !current && "bg-slate-100 text-slate-400",
                          )}
                        >
                          {done ? (
                            <motion.span
                              initial={{ scale: 0 }}
                              animate={{ scale: 1 }}
                              transition={{ type: "spring", stiffness: 500, damping: 24 }}
                            >
                              <Check className="h-3 w-3 stroke-[3]" />
                            </motion.span>
                          ) : (
                            <span>{current ? "●" : "○"}</span>
                          )}
                          <span>{stage}</span>
                        </span>
                        {idx < SCAN_STAGES.length - 1 && (
                          <span className="text-slate-300">→</span>
                        )}
                      </div>
                    );
                  })}
                </div>

                <h2 className="text-xl font-bold text-slate-900 text-center">
                  {uploadError
                    ? "简历解析遇到问题"
                    : "正在为你构建结构化适配档案并定位匹配依据…"}
                </h2>
                {uploadError && (
                  <div className="flex items-center gap-3">
                    <span className="text-xs text-red-600">{uploadError}</span>
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => {
                        setUploadError(null);
                        setDirection(-1);
                        setStep(2);
                      }}
                    >
                      返回重传
                    </Button>
                  </div>
                )}
              </div>

              {/* Center mint feature card with live scan-line skeleton */}
              <div className="w-full max-w-5xl rounded-3xl mint-gradient border border-emerald-200/70 p-8 lg:p-10 flex flex-col lg:flex-row items-center justify-between gap-8">
                <div className="lg:w-[320px] flex flex-col gap-3.5">
                  <span className="inline-flex w-fit items-center gap-1 px-3 py-1 rounded-full bg-[#0F172A] text-white text-xs font-semibold">
                    <Sparkles className="h-3 w-3 text-mint-500" />
                    核心亮点
                  </span>
                  <h3 className="text-2xl font-bold leading-snug text-[#031A16]">
                    为每一份推荐附带可核验的简历与岗位原文依据
                  </h3>
                  <p className="text-xs leading-relaxed text-slate-600">
                    精准识别 C++、Node.js、LangGraph 等专业技能不被切碎，结合多路检索帮助你更快锁定高契合机会。
                  </p>
                </div>

                <div className="flex-1 flex flex-row items-center justify-center">
                  {/* Left floating skill pills */}
                  <div className="relative z-10 -mr-8 hidden sm:flex flex-col gap-2 self-end mb-6">
                    <motion.span
                      animate={reduced ? undefined : { y: [0, -4, 0] }}
                      transition={{ duration: 3, repeat: Infinity, ease: "easeInOut" }}
                      className="px-3 py-1.5 rounded-full bg-white border border-hairline shadow-sm text-xs font-semibold text-slate-800 whitespace-nowrap"
                    >
                      • Python
                    </motion.span>
                    <motion.span
                      animate={reduced ? undefined : { y: [0, -4, 0] }}
                      transition={{ duration: 3.4, delay: 0.4, repeat: Infinity, ease: "easeInOut" }}
                      className="px-3 py-1.5 rounded-full bg-white border border-hairline shadow-sm text-xs font-semibold text-slate-800 whitespace-nowrap"
                    >
                      • LangGraph
                    </motion.span>
                    <span className="px-3 py-1.5 rounded-full bg-mint-50 border border-mint-500/50 shadow-sm text-xs font-semibold text-ink-800 whitespace-nowrap">
                      🛡️ 隐私已脱敏
                    </span>
                  </div>

                  {/* Pure white skeleton card with animated mint scan-line */}
                  <div className="relative w-[340px] sm:w-[370px] rounded-2xl bg-white border border-hairline shadow-sm p-6 flex flex-col gap-4 overflow-hidden">
                    {!reduced && !uploadError && (
                      <motion.div
                        aria-hidden="true"
                        className="pointer-events-none absolute inset-x-0 h-14 z-20"
                        style={{
                          background:
                            "linear-gradient(180deg, rgba(0,229,153,0) 0%, rgba(0,229,153,0.22) 50%, rgba(0,229,153,0) 100%)",
                          borderBottom: "1.5px solid rgba(0,229,153,0.65)",
                        }}
                        initial={{ top: "-16%" }}
                        animate={{ top: "105%" }}
                        transition={{
                          duration: 2.1,
                          repeat: Infinity,
                          ease: "easeInOut",
                        }}
                      />
                    )}
                    <div className="flex items-center justify-between border-b border-hairline pb-3">
                      <div className="flex flex-col gap-1.5">
                        <span className="text-sm font-bold text-slate-900">
                          候选人档案（隐私已保护）
                        </span>
                        <div className="flex gap-2">
                          <span className="h-2.5 w-20 rounded bg-slate-200" />
                          <span className="h-2.5 w-14 rounded bg-slate-100" />
                        </div>
                      </div>
                      <span className="px-2 py-0.5 rounded bg-mint-50 text-[11px] font-medium text-ink-800">
                        {graduationCohort} 届{educationLevel}
                      </span>
                    </div>

                    <div className="flex flex-col gap-2">
                      <span className="text-[11px] font-semibold text-slate-500">
                        教育背景
                      </span>
                      <div className="h-3 w-full rounded bg-mint-500/20" />
                      <div className="h-2.5 w-3/4 rounded bg-slate-100" />
                    </div>

                    <div className="flex flex-col gap-2">
                      <span className="text-[11px] font-semibold text-slate-500">
                        核心技能
                      </span>
                      <div className="flex flex-wrap gap-1.5">
                        {["Python", "FastAPI", "LangGraph", "React"].map((s) => (
                          <span
                            key={s}
                            className="px-2 py-0.5 rounded bg-mint-50 text-[11px] font-medium text-ink-800"
                          >
                            {s}
                          </span>
                        ))}
                      </div>
                    </div>

                    <div className="flex flex-col gap-2">
                      <span className="text-[11px] font-semibold text-slate-500">
                        项目与实习经历
                      </span>
                      <div className="h-2.5 w-full rounded bg-slate-100" />
                      <div className="h-3 w-5/6 rounded bg-mint-500/20" />
                      <div className="h-2.5 w-2/3 rounded bg-slate-100" />
                    </div>
                  </div>

                  {/* Right floating semicircular gauge */}
                  <div className="relative z-10 -ml-8 self-start mt-4 hidden sm:flex w-40 rounded-2xl bg-white border border-hairline shadow-sm p-3 flex-col items-center gap-1">
                    <svg width="110" height="62" viewBox="0 0 116 66">
                      <path
                        d="M 14 58 A 44 44 0 0 1 102 58"
                        fill="none"
                        stroke="#E5E7EB"
                        strokeWidth="8"
                        strokeLinecap="round"
                      />
                      <motion.path
                        d="M 14 58 A 44 44 0 0 1 97 38"
                        fill="none"
                        stroke="#00E599"
                        strokeWidth="8"
                        strokeLinecap="round"
                        initial={{ pathLength: 0 }}
                        animate={{ pathLength: 1 }}
                        transition={{ duration: reduced ? 0 : 1.4, ease: EASE_OUT_EXPO }}
                      />
                      <text
                        x="58"
                        y="48"
                        textAnchor="middle"
                        fill="#0F172A"
                        fontSize="20"
                        fontWeight="700"
                      >
                        9.0
                      </text>
                    </svg>
                    <span className="px-2 py-0.5 rounded bg-mint-50 text-[10px] font-bold text-ink-800">
                      技能与语义匹配
                    </span>
                    <span className="text-[10px] text-slate-500">智能排序进行中</span>
                  </div>
                </div>
              </div>
            </motion.section>
          )}
        </AnimatePresence>
      </div>
    </div>
  );
}
