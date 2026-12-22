import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import {
  Check,
  Copy,
  ExternalLink,
  Mail,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";

import type {
  AnnotatedJdChunk,
  ApplyChannels,
  CopilotActionType,
  EvidenceHighlightSpan,
  GateCheckItem,
  JobDetail,
  MatchEvidenceDetail,
  UserProfile,
} from "@/types/api";
import { api } from "@/lib/api";
import { EASE_OUT_EXPO, SPRING_DRAWER } from "@/lib/motion";
import {
  buildInitialCoverLetter,
  buildStandardEmailSubject,
  clearMailDraft,
  loadMailDraft,
  MAILTO_SAFE_MAX_LENGTH,
  resolveDeliveryContact,
  saveMailDraft,
} from "@/lib/storage";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { CompanyAvatar } from "@/components/CompanyAvatar";
import { MatchScoreRing } from "@/components/MatchScoreRing";
import { cn } from "@/lib/utils";

const DIM_LABELS: Record<GateCheckItem["dimension"], string> = {
  education: "学历要求",
  graduation_cohort: "毕业届别",
  min_internship_months: "实习时长",
};

const HARD_LABEL_PREFIX: Record<GateCheckItem["dimension"], string> = {
  education: "degree:",
  graduation_cohort: "graduation_cohort:",
  min_internship_months: "min_internship_months:",
};

const HARD_DIM_FALLBACK_KEYWORDS: Record<GateCheckItem["dimension"], string[]> = {
  education: ["本科", "硕士", "博士", "研究生", "大专", "专科", "学历", "学位"],
  graduation_cohort: ["2025", "2026", "2027", "2028", "应届", "届", "毕业生"],
  min_internship_months: ["个月", "实习期", "每周", "天/周", "到岗", "实习时长"],
};

const SKILL_ALIAS_GROUPS: ReadonlyArray<ReadonlyArray<string>> = [
  ["C++", "CPP", "C/C++"],
  ["C#", "CSharp"],
  [".NET", "ASP.NET", "DotNet"],
  ["Node.js", "NodeJS"],
  ["Go", "Golang"],
  ["JavaScript", "JS", "ES6"],
  ["TypeScript", "TS"],
  ["React", "React.js", "ReactJS"],
  ["Vue", "Vue.js", "Vue3", "Vue2"],
  ["PostgreSQL", "Postgres", "pgvector", "pgsql"],
  ["MySQL", "SQL", "SQLite"],
  ["Docker", "Docker Compose"],
  ["Kubernetes", "K8s"],
  ["PyTorch", "Torch"],
  ["Transformers", "HuggingFace", "Hugging Face"],
  ["Scikit-learn", "sklearn"],
  ["Pandas", "NumPy"],
  ["YOLOv8", "YOLO", "YOLOv5", "OpenCV"],
  ["BGE-M3", "BAAI/bge-m3"],
  ["LangGraph", "LangChain"],
  ["RAG", "检索增强生成", "检索增强"],
  ["MCP", "Model Context Protocol"],
  ["Text-to-SQL", "NL2SQL", "Text2SQL"],
  ["LLM", "大模型", "大语言模型", "Large Language Model", "AI Agent", "智能体"],
  ["Git", "GitHub", "GitLab"],
  ["Linux", "Shell", "Bash"],
  ["Spring Boot", "SpringBoot", "Spring Cloud"],
];

function getSkillAliases(skill: string): string[] {
  const norm = skill.trim().toLowerCase();
  if (!norm) return [];
  const matched = new Set<string>([skill.trim()]);
  for (const grp of SKILL_ALIAS_GROUPS) {
    if (grp.some((g) => g.toLowerCase() === norm)) {
      for (const g of grp) matched.add(g);
    }
  }
  return Array.from(matched).sort((a, b) => b.length - a.length);
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function buildSkillRegex(skill: string): RegExp | null {
  const aliases = getSkillAliases(skill);
  if (aliases.length === 0) return null;
  const parts = aliases.map((term) => {
    const esc = escapeRegExp(term);
    const firstAscii = /^[A-Za-z0-9_]/.test(term);
    const lastAscii = /[A-Za-z0-9_]$/.test(term);
    const pre = firstAscii ? "(?<![A-Za-z0-9_])" : "";
    const suf = lastAscii ? "(?![A-Za-z0-9_+.#])" : "";
    return `${pre}${esc}${suf}`;
  });
  return new RegExp(`(${parts.join("|")})`, "gi");
}

interface ParsedJdLine {
  isHeading: boolean;
  headingLevel: number;
  cleanText: string;
}

function parseCleanJdLines(rawText: string): ParsedJdLine[] {
  const lines = rawText.replace(/\r\n/g, "\n").split("\n");
  const out: ParsedJdLine[] = [];
  for (const rawLine of lines) {
    const headingMatch = rawLine.match(/^\s*(#{1,6})\s+(.+?)\s*#*$/);
    if (headingMatch) {
      const cleanHeading = headingMatch[2].replace(/\*\*(.+?)\*\*/g, "$1").trim();
      if (cleanHeading) {
        out.push({
          isHeading: true,
          headingLevel: headingMatch[1].length,
          cleanText: cleanHeading,
        });
      }
      continue;
    }
    const cleanedLine = rawLine.replace(/\*\*(.+?)\*\*/g, "$1");
    out.push({
      isHeading: false,
      headingLevel: 0,
      cleanText: cleanedLine,
    });
  }
  return out;
}

function renderInlineHighlightedText(
  text: string,
  regex: RegExp | null,
  activeKind: "matched" | "missing" | null,
  staticRegex: RegExp | null,
  staticStatusByLower: Map<string, "matched" | "missing">,
  keyPrefix: string,
): React.ReactNode {
  if (!text) return null;

  // Prefer active hovered/clicked skill regex for crisp focused highlighting,
  // while still rendering static verified/missing highlights across the JD.
  const combinedParts: string[] = [];
  if (regex) combinedParts.push(regex.source);
  if (staticRegex) combinedParts.push(staticRegex.source);
  if (combinedParts.length === 0) return text;

  const masterRe = new RegExp(combinedParts.join("|"), "gi");
  const nodes: React.ReactNode[] = [];
  let lastIdx = 0;
  let match: RegExpExecArray | null;
  let segIdx = 0;

  while ((match = masterRe.exec(text)) !== null) {
    const hit = match[0];
    if (!hit) {
      masterRe.lastIndex += 1;
      continue;
    }
    if (match.index > lastIdx) {
      nodes.push(
        <span key={`${keyPrefix}-t-${lastIdx}`}>
          {text.slice(lastIdx, match.index)}
        </span>,
      );
    }
    const isActiveHit = regex ? new RegExp(`^(?:${regex.source})$`, "i").test(hit) : false;
    const fallbackKind = staticStatusByLower.get(hit.toLowerCase()) ?? "matched";
    const kind = isActiveHit && activeKind ? activeKind : fallbackKind;

    nodes.push(
      <mark
        key={`${keyPrefix}-m-${match.index}-${segIdx}`}
        className={cn(
          "px-1 py-0.5 rounded font-medium transition-all",
          kind === "matched" ? "mint-highlight" : "amber-highlight",
          isActiveHit &&
            (kind === "matched"
              ? "ring-2 ring-emerald-400 bg-emerald-200/95 text-emerald-950 font-semibold"
              : "ring-2 ring-amber-400 bg-amber-200/95 text-amber-950 font-semibold"),
        )}
      >
        {hit}
      </mark>,
    );
    lastIdx = match.index + hit.length;
    segIdx += 1;
  }

  if (lastIdx < text.length) {
    nodes.push(
      <span key={`${keyPrefix}-tail`}>{text.slice(lastIdx)}</span>,
    );
  }
  return nodes.length > 0 ? nodes : text;
}

function sanitizeGateReason(reason: string): string {
  return reason
    .replace(/Tier\s*1\s*\/\s*2/gi, "原文")
    .replace(/\(status=[^)]+\)/gi, "")
    .replace(/证据核验/g, "原文确认")
    .trim();
}

export interface MatchEvidenceDrawerProps {
  open: boolean;
  jobId: string | null;
  resumeId: string | null;
  matchingVersion?: number;
  profile: UserProfile | null;
  scrollToApply?: boolean;
  onClose: () => void;
  onOpenCompany: (companyName: string) => void;
  onAskCopilot: (context: {
    actionType?: CopilotActionType;
    jobId?: string;
    jobTitle?: string;
    companyName?: string;
    resumeId?: string | null;
    prompt?: string;
    autoSend?: boolean;
  }) => void;
  onApplied?: (jobId: string) => void;
}

export function MatchEvidenceDrawer({
  open,
  jobId,
  resumeId,
  matchingVersion = 0,
  profile,
  scrollToApply = false,
  onClose,
  onOpenCompany,
  onAskCopilot,
  onApplied,
}: MatchEvidenceDrawerProps) {
  const { toast } = useToast();
  const reduced = useReducedMotion();

  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [evidence, setEvidence] = useState<MatchEvidenceDetail | null>(null);
  const [jobDetail, setJobDetail] = useState<JobDetail | null>(null);

  // Interactive evidence highlight & clause linking
  const [activeTerm, setActiveTerm] = useState<string | null>(null);
  const [activeKind, setActiveKind] = useState<"matched" | "missing" | null>(null);
  const [hoveredSkill, setHoveredSkill] = useState<{
    term: string;
    kind: "matched" | "missing";
  } | null>(null);
  const [focusedClauseId, setFocusedClauseId] = useState<string | null>(null);
  const [focusedClauseKind, setFocusedClauseKind] = useState<"matched" | "missing">("matched");
  const cycleIndexRef = useRef<Map<string, number>>(new Map());
  const focusTimerRef = useRef<number | null>(null);
  const clauseRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const applySectionRef = useRef<HTMLDivElement | null>(null);
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);

  // Editable email composer state (localStorage persisted under jobpilot_mail_draft_{jobId})
  const [mailTo, setMailTo] = useState("");
  const [mailSubject, setMailSubject] = useState("");
  const [mailBody, setMailBody] = useState("");
  const [copiedBody, setCopiedBody] = useState(false);
  const [applied, setApplied] = useState(false);
  const [draftSavedHint, setDraftSavedHint] = useState(false);

  const deliveryContact = useMemo(
    () =>
      open
        ? resolveDeliveryContact(profile)
        : { contact_name: "", contact_email: "", contact_phone: "" },
    [open, profile],
  );

  const title = evidence?.title ?? jobDetail?.title ?? "岗位详情";
  const companyName = evidence?.company_name ?? jobDetail?.company_name ?? null;
  const applyChannels: ApplyChannels = useMemo(
    () =>
      evidence?.apply_channels ??
      jobDetail?.apply_channels ?? { apply_urls: [], apply_emails: [], source_urls: [] },
    [evidence, jobDetail],
  );

  const initEmailComposer = useCallback(
    (
      targetJobId: string,
      jobTitle: string,
      company: string | null,
      matchedSkills: string[],
      emails: string[],
      forceReset: boolean,
    ) => {
      if (!forceReset) {
        const cached = loadMailDraft(targetJobId, profile?.id);
        if (cached) {
          setMailTo(cached.to);
          setMailSubject(cached.subject);
          setMailBody(cached.body);
          return;
        }
      }
      const contact = resolveDeliveryContact(profile);
      setMailTo(emails[0] ?? "");
      setMailSubject(buildStandardEmailSubject(jobTitle, contact, profile));
      setMailBody(
        buildInitialCoverLetter(jobTitle, company, matchedSkills, contact, profile),
      );
    },
    [profile],
  );

  // Load evidence or public job detail when drawer opens
  useEffect(() => {
    if (!open || !jobId) return;
    let cancelled = false;
    setLoading(true);
    setErrorMsg(null);
    setEvidence(null);
    setJobDetail(null);
    setActiveTerm(null);
    setActiveKind(null);
    setHoveredSkill(null);
    setFocusedClauseId(null);
    cycleIndexRef.current.clear();
    setApplied(false);
    setCopiedBody(false);

    const run = async () => {
      try {
        if (resumeId) {
          const ev = await api.getEvidence(jobId, resumeId);
          if (cancelled) return;
          setEvidence(ev);
          initEmailComposer(
            ev.job_id,
            ev.title,
            ev.company_name,
            ev.matched_skills,
            ev.apply_channels.apply_emails,
            false,
          );
        } else {
          const detail = await api.getJob(jobId);
          if (cancelled) return;
          setJobDetail(detail);
          initEmailComposer(
            detail.id,
            detail.title,
            detail.company_name,
            [],
            detail.apply_channels.apply_emails,
            false,
          );
        }
      } catch (err) {
        if (cancelled) return;
        setErrorMsg(err instanceof Error ? err.message : "加载匹配详情失败");
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    void run();
    return () => {
      cancelled = true;
    };
  }, [open, jobId, resumeId, matchingVersion, initEmailComposer]);

  // ESC to close
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  // Scroll to apply section when launched via "去投递"
  useEffect(() => {
    if (!open || !scrollToApply || loading) return;
    const t = window.setTimeout(() => {
      applySectionRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 280);
    return () => window.clearTimeout(t);
  }, [open, scrollToApply, loading]);

  // Debounced localStorage draft autosave (does NOT touch backend DB)
  useEffect(() => {
    if (!open || !jobId || loading || (!evidence && !jobDetail)) return;
    const t = window.setTimeout(() => {
      saveMailDraft(jobId, { to: mailTo, subject: mailSubject, body: mailBody }, profile?.id);
      setDraftSavedHint(true);
    }, 450);
    return () => window.clearTimeout(t);
  }, [open, jobId, loading, evidence, jobDetail, mailTo, mailSubject, mailBody]);

  const jdChunksToRender: AnnotatedJdChunk[] = useMemo(() => {
    if (evidence) return evidence.jd_chunks;
    if (!jobDetail) return [];
    if (jobDetail.description_chunks && jobDetail.description_chunks.length > 0) {
      return jobDetail.description_chunks.map((c) => ({
        chunk_id: c.chunk_id,
        text: c.text,
        highlights: [],
      }));
    }
    return [{ chunk_id: "c1", text: jobDetail.description_clean, highlights: [] }];
  }, [evidence, jobDetail]);

  const effectiveSkillFocus = hoveredSkill ?? (activeTerm && activeKind ? { term: activeTerm, kind: activeKind } : null);

  const activeSkillRegex = useMemo(() => {
    if (!effectiveSkillFocus) return null;
    if (effectiveSkillFocus.term in HARD_DIM_FALLBACK_KEYWORDS) {
      const kws = HARD_DIM_FALLBACK_KEYWORDS[effectiveSkillFocus.term as GateCheckItem["dimension"]];
      return new RegExp(`(${kws.map(escapeRegExp).join("|")})`, "gi");
    }
    return buildSkillRegex(effectiveSkillFocus.term);
  }, [effectiveSkillFocus]);

  const staticSkillHighlightMeta = useMemo(() => {
    const map = new Map<string, "matched" | "missing">();
    const regexSources: string[] = [];
    if (evidence) {
      for (const sk of evidence.matched_skills) {
        for (const al of getSkillAliases(sk)) {
          map.set(al.toLowerCase(), "matched");
        }
        const r = buildSkillRegex(sk);
        if (r) regexSources.push(r.source);
      }
      for (const sk of [...evidence.missing_required_skills, ...evidence.missing_preferred_skills]) {
        for (const al of getSkillAliases(sk)) {
          if (!map.has(al.toLowerCase())) {
            map.set(al.toLowerCase(), "missing");
          }
        }
        const r = buildSkillRegex(sk);
        if (r) regexSources.push(r.source);
      }
    }
    const regex = regexSources.length > 0 ? new RegExp(regexSources.join("|"), "gi") : null;
    return { regex, map };
  }, [evidence]);

  const matchingClauseIdsForHover = useMemo(() => {
    if (!activeSkillRegex) return new Set<string>();
    const ids = new Set<string>();
    for (const ch of jdChunksToRender) {
      activeSkillRegex.lastIndex = 0;
      if (activeSkillRegex.test(ch.text)) {
        ids.add(ch.chunk_id);
      }
    }
    return ids;
  }, [activeSkillRegex, jdChunksToRender]);

  const flashClauseFocus = (clauseId: string, kind: "matched" | "missing") => {
    setFocusedClauseId(clauseId);
    setFocusedClauseKind(kind);
    if (focusTimerRef.current) {
      window.clearTimeout(focusTimerRef.current);
    }
    focusTimerRef.current = window.setTimeout(() => {
      setFocusedClauseId((prev) => (prev === clauseId ? null : prev));
    }, 2600);
  };

  // Click skill tag or qualification card -> smooth scroll right pane, cycle multi-matches & fallback cleanly
  const handleJumpToSkillOrGate = (
    term: string,
    kind: "matched" | "missing",
    spanPredicate?: (span: EvidenceHighlightSpan) => boolean,
  ) => {
    setActiveTerm(term);
    setActiveKind(kind);

    const matchedIds: string[] = [];
    const termRegex =
      term in HARD_DIM_FALLBACK_KEYWORDS
        ? new RegExp(
            `(${HARD_DIM_FALLBACK_KEYWORDS[term as GateCheckItem["dimension"]].map(escapeRegExp).join("|")})`,
            "i",
          )
        : buildSkillRegex(term);

    for (const ch of jdChunksToRender) {
      const hasSpan = spanPredicate ? ch.highlights.some(spanPredicate) : false;
      let hasText = false;
      if (termRegex) {
        termRegex.lastIndex = 0;
        hasText = termRegex.test(ch.text);
      }
      if (hasSpan || hasText) {
        matchedIds.push(ch.chunk_id);
      }
    }

    if (matchedIds.length > 0) {
      const prevIdx = cycleIndexRef.current.get(term) ?? -1;
      const nextIdx = (prevIdx + 1) % matchedIds.length;
      cycleIndexRef.current.set(term, nextIdx);
      const targetId = matchedIds[nextIdx];
      const clauseEl = clauseRefs.current.get(targetId);
      if (clauseEl) {
        clauseEl.scrollIntoView({ behavior: "smooth", block: "center" });
        flashClauseFocus(targetId, kind);
        if (matchedIds.length > 1 && prevIdx >= 0) {
          toast({
            title: `已定位「${DIM_LABELS[term as GateCheckItem["dimension"]] ?? term}」（第 ${nextIdx + 1}/${matchedIds.length} 处）`,
            variant: "default",
            durationMs: 1800,
          });
        }
        return;
      }
    }

    // Fallback: locate the most relevant requirement paragraph so click NEVER feels dead
    const fallbackChunk =
      jdChunksToRender.find((c) => /(要求|任职|资格|具备|熟悉|优先|技能|职责)/.test(c.text)) ??
      jdChunksToRender[0];
    if (fallbackChunk) {
      const el = clauseRefs.current.get(fallbackChunk.chunk_id);
      el?.scrollIntoView({ behavior: "smooth", block: "center" });
      flashClauseFocus(fallbackChunk.chunk_id, kind);
      toast({
        title: "原文未出现该词的精确字面",
        description: "已为你定位至最相关的岗位要求段落。",
        variant: "default",
        durationMs: 2400,
      });
    }
  };

  const handleCopyFullBody = async () => {
    try {
      await navigator.clipboard.writeText(mailBody);
      setCopiedBody(true);
      toast({ title: "已复制完整邮件正文", variant: "success" });
      window.setTimeout(() => setCopiedBody(false), 2000);
    } catch {
      toast({ title: "复制失败，请手动全选复制", variant: "warning" });
    }
  };

  const handleOpenMailClient = async () => {
    const recipient = mailTo.trim();
    const encSubject = encodeURIComponent(mailSubject);
    const encBody = encodeURIComponent(mailBody);
    const fullUrl = `mailto:${recipient}?subject=${encSubject}&body=${encBody}`;

    if (fullUrl.length > MAILTO_SAFE_MAX_LENGTH) {
      try {
        await navigator.clipboard.writeText(mailBody);
      } catch {
        // Ignore clipboard fallback errors
      }
      toast({
        title: "正文较长，已自动复制到剪贴板",
        description: "已为你带入收件人与主题唤起邮箱，粘贴即可发送。",
        variant: "warning",
        durationMs: 4500,
      });
      window.location.href = `mailto:${recipient}?subject=${encSubject}`;
      return;
    }
    window.location.href = fullUrl;
  };

  const handleRestoreDraft = () => {
    if (!jobId) return;
    clearMailDraft(jobId, profile?.id);
    initEmailComposer(
      jobId,
      title,
      companyName,
      evidence?.matched_skills ?? [],
      applyChannels.apply_emails,
      true,
    );
    setDraftSavedHint(false);
    toast({ title: "已恢复推荐初稿", variant: "default" });
  };

  const handleMarkApplied = async () => {
    if (!jobId) return;
    try {
      await api.submitFeedback({ job_id: jobId, action: "applied" });
      setApplied(true);
      onApplied?.(jobId);
      toast({
        title: "已标记为已投递",
        description: `${title} 已归档到「我的收藏与投递」。`,
        variant: "success",
      });
    } catch {
      toast({ title: "记录投递状态失败，请重试", variant: "error" });
    }
  };

  const unknownCount = evidence
    ? evidence.gate_checks.filter((g) => g.status === "unknown").length
    : 0;

  return (
    <AnimatePresence>
      {open && (
        <div
          className="fixed inset-0 z-50 flex justify-end"
          role="dialog"
          aria-modal="true"
          aria-label="岗位匹配详情"
        >
          {/* Linear ultra-light frosted glass overlay */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            onClick={onClose}
            className="fixed inset-0 bg-[#0F172A]/15 backdrop-blur-[3px]"
          />

          {/* Floating rounded right drawer (12px gap top/right/bottom) */}
          <motion.div
            initial={reduced ? { opacity: 0 } : { opacity: 0, x: 48 }}
            animate={{ opacity: 1, x: 0 }}
            exit={reduced ? { opacity: 0 } : { opacity: 0, x: 48 }}
            transition={reduced ? { duration: 0.15 } : SPRING_DRAWER}
            className="relative z-10 m-0 sm:m-3 h-[100dvh] sm:h-[calc(100dvh-24px)] w-full sm:w-[min(1160px,calc(100vw-24px))] rounded-none sm:rounded-2xl border-0 sm:border border-[#E5E7EB] bg-[#F7F8FA] shadow-2xl overflow-hidden flex flex-col"
          >
            {/* Header */}
            <header className="bg-white border-b border-[#E5E7EB] px-4 sm:px-6 py-3 sm:py-4 flex items-center justify-between gap-3 sm:gap-4 shrink-0">
              <div className="flex items-center gap-3.5 min-w-0">
                <CompanyAvatar name={companyName ?? title} size="md" />
                <div className="flex flex-col gap-0.5 min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="px-2 py-0.5 rounded-full text-[11px] font-medium bg-mint-50 text-ink-800 border border-emerald-200/80">
                      岗位匹配详情
                    </span>
                    {companyName && (
                      <span className="text-xs font-medium text-slate-600 truncate">
                        {companyName}
                      </span>
                    )}
                  </div>
                  <h2 className="text-lg font-semibold text-slate-900 truncate">
                    {loading ? "正在加载岗位详情…" : title}
                  </h2>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() =>
                    onAskCopilot({
                      jobId: jobId ?? undefined,
                      jobTitle: title,
                      companyName: companyName ?? undefined,
                      resumeId,
                      autoSend: false,
                    })
                  }
                  className="bg-[#F9FAFB] active:scale-[0.98]"
                >
                  <Sparkles className="h-3.5 w-3.5 text-emerald-600" />
                  <span>问 AI 副驾驶</span>
                </Button>
                {companyName && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => onOpenCompany(companyName)}
                    className="hidden sm:inline-flex active:scale-[0.98]"
                  >
                    <span>公司信息与面经</span>
                    <ExternalLink className="h-3 w-3 text-slate-400" />
                  </Button>
                )}
                <button
                  type="button"
                  aria-label="关闭抽屉"
                  onClick={onClose}
                  className="w-8 h-8 rounded-lg border border-hairline bg-white hover:bg-slate-100 flex items-center justify-center text-slate-500 transition-colors"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            </header>

            {/* Body: independent dual-column scrolling on desktop, natural single scroll on mobile */}
            <div className="flex-1 min-h-0 overflow-y-auto lg:overflow-hidden p-4 sm:p-6 pb-[max(1rem,env(safe-area-inset-bottom))]">
              {loading ? (
                <div className="flex flex-col lg:flex-row gap-6">
                  <div className="lg:w-[390px] shrink-0 flex flex-col gap-4">
                    <Skeleton className="h-40 rounded-2xl" />
                    <Skeleton className="h-44 rounded-2xl" />
                    <Skeleton className="h-52 rounded-2xl" />
                  </div>
                  <div className="flex-1 flex flex-col gap-4">
                    <Skeleton className="h-64 rounded-2xl" />
                    <Skeleton className="h-40 rounded-2xl" />
                    <Skeleton className="h-56 rounded-2xl" />
                  </div>
                </div>
              ) : errorMsg ? (
                <div className="bg-white rounded-2xl border border-red-200 p-8 text-center text-xs text-red-700">
                  {errorMsg}
                </div>
              ) : (
                <div
                  className={cn(
                    "flex flex-col gap-5",
                    evidence
                      ? "lg:grid lg:grid-cols-[390px_minmax(0,1fr)] lg:h-full lg:min-h-0"
                      : "lg:h-full lg:min-h-0",
                  )}
                >
                  {/* Left column: independent scroll with score ring, breakdowns, qualifications, skills */}
                  {evidence && (
                    <aside className="w-full lg:h-full lg:min-h-0 lg:overflow-y-auto lg:pr-1.5 flex flex-col gap-4">
                      <MatchScoreRing
                        score={evidence.score_breakdown.match_score}
                        gateStatus={evidence.gate_status}
                        unknownCount={unknownCount}
                        variant="compact"
                        summaryText={
                          evidence.missing_required_skills.length === 0
                            ? "你的简历与岗位核心要求高度契合，可优先准备投递。"
                            : `已匹配 ${evidence.matched_skills.length} 项技能，建议关注 ${evidence.missing_required_skills.slice(0, 2).join("、")}。`
                        }
                      />

                      {/* 3-dimension progress bars */}
                      <section className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-3.5">
                        <div className="flex items-center justify-between">
                          <h3 className="text-sm font-semibold text-slate-900">匹配度拆解</h3>
                          <span className="text-xs text-slate-400">满分 100%</span>
                        </div>

                        {[
                          {
                            label: "经历与岗位契合度",
                            weight: "权重 45%",
                            value: evidence.score_breakdown.s_semantic,
                          },
                          {
                            label: "核心技能匹配",
                            weight: "权重 35%",
                            value: evidence.score_breakdown.s_skill,
                          },
                          {
                            label: "求职偏好契合",
                            weight: "权重 20%",
                            value: evidence.score_breakdown.s_preference,
                          },
                        ].map((dim) => {
                          const pct = Math.round(Math.max(0, Math.min(1, dim.value)) * 100);
                          return (
                            <div key={dim.label} className="flex flex-col gap-1.5">
                              <div className="flex items-center justify-between text-xs">
                                <span className="flex items-center gap-1.5">
                                  <span className="font-medium text-slate-700">{dim.label}</span>
                                  <span className="text-[11px] text-slate-400">{dim.weight}</span>
                                </span>
                                <span className="font-semibold text-slate-900">{pct}%</span>
                              </div>
                              <div className="w-full h-2 bg-slate-100 rounded-full overflow-hidden">
                                <motion.div
                                  className="h-full bg-emerald-500 rounded-full"
                                  initial={reduced ? { width: `${pct}%` } : { width: "0%" }}
                                  animate={{ width: `${pct}%` }}
                                  transition={{ duration: reduced ? 0 : 0.65, ease: EASE_OUT_EXPO }}
                                />
                              </div>
                            </div>
                          );
                        })}
                      </section>

                      {/* Qualification checks (linked scroll to JD) */}
                      <section className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-3">
                        <div className="flex items-center justify-between">
                          <h3 className="text-sm font-semibold text-slate-900">基本条件核对</h3>
                          {unknownCount > 0 && (
                            <span className="px-2 py-0.5 rounded-full text-[11px] font-medium bg-amber-50 text-amber-800 border border-amber-200">
                              {unknownCount} 项需确认
                            </span>
                          )}
                        </div>
                        <div className="flex flex-col gap-2">
                          {evidence.gate_checks.map((check) => {
                            const prefix = HARD_LABEL_PREFIX[check.dimension];
                            const kindForCheck: "matched" | "missing" =
                              check.status === "pass" ? "matched" : "missing";
                            return (
                              <button
                                key={check.dimension}
                                type="button"
                                onClick={() =>
                                  handleJumpToSkillOrGate(
                                    check.dimension,
                                    kindForCheck,
                                    (sp) =>
                                      sp.category === "hard_requirement" &&
                                      sp.label.startsWith(prefix),
                                  )
                                }
                                onMouseEnter={() =>
                                  setHoveredSkill({
                                    term: check.dimension,
                                    kind: kindForCheck,
                                  })
                                }
                                onMouseLeave={() => setHoveredSkill(null)}
                                className={cn(
                                  "w-full text-left p-3 rounded-xl border flex flex-col gap-1 transition-all",
                                  check.status === "pass" && "bg-[#F9FAFB] border-[#EAEEF2] hover:border-emerald-300",
                                  check.status === "unknown" && "bg-amber-50/70 border-amber-200 hover:border-amber-400",
                                  check.status === "fail" && "bg-rose-50/70 border-rose-200 hover:border-rose-400",
                                  activeTerm === check.dimension && "ring-2 ring-mint-500/40",
                                )}
                              >
                                <div className="flex items-center justify-between w-full">
                                  <span className="text-xs font-semibold text-slate-900">
                                    {DIM_LABELS[check.dimension]}
                                  </span>
                                  <span
                                    className={cn(
                                      "px-2 py-0.5 rounded-md text-[11px] font-medium",
                                      check.status === "pass" && "bg-emerald-50 text-emerald-700",
                                      check.status === "unknown" && "bg-amber-100 text-amber-800",
                                      check.status === "fail" && "bg-rose-100 text-rose-700",
                                    )}
                                  >
                                    {check.status === "pass"
                                      ? "✓ 符合"
                                      : check.status === "fail"
                                        ? "✕ 不符合"
                                        : "▲ 待确认"}
                                  </span>
                                </div>
                                <p className="text-[11px] leading-relaxed text-slate-600">
                                  {sanitizeGateReason(check.reason)}
                                </p>
                              </button>
                            );
                          })}
                        </div>
                      </section>

                      {/* Skill match chips (interactive link to JD) */}
                      <section className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-3">
                        <div className="flex items-center justify-between">
                          <h3 className="text-sm font-semibold text-slate-900">技能匹配</h3>
                          <span className="text-[11px] text-slate-500">
                            点击或悬停可定位原文
                          </span>
                        </div>
                        {evidence.matched_skills.length > 0 && (
                          <div className="flex flex-col gap-2">
                            <span className="text-[11px] font-medium text-slate-500">
                              简历已体现
                            </span>
                            <div className="flex flex-wrap gap-1.5">
                              {evidence.matched_skills.map((sk) => (
                                <button
                                  key={sk}
                                  type="button"
                                  onClick={() =>
                                    handleJumpToSkillOrGate(
                                      sk,
                                      "matched",
                                      (sp) => sp.label.toLowerCase() === sk.toLowerCase(),
                                    )
                                  }
                                  onMouseEnter={() =>
                                    setHoveredSkill({ term: sk, kind: "matched" })
                                  }
                                  onMouseLeave={() => setHoveredSkill(null)}
                                  className={cn(
                                    "px-2.5 py-1 rounded-lg text-xs font-medium bg-emerald-50 text-emerald-800 border border-emerald-200 transition-all hover:bg-mint-500/25 active:scale-[0.97]",
                                    (activeTerm === sk || hoveredSkill?.term === sk) &&
                                      "ring-2 ring-mint-500/60 bg-emerald-100/80",
                                  )}
                                >
                                  ✓ {sk}
                                </button>
                              ))}
                            </div>
                          </div>
                        )}
                        {(evidence.missing_required_skills.length > 0 ||
                          evidence.missing_preferred_skills.length > 0) && (
                          <div className="pt-2.5 border-t border-slate-100 flex flex-col gap-2">
                            <span className="text-[11px] font-medium text-slate-500">
                              岗位提及但简历未体现
                            </span>
                            <div className="flex flex-wrap gap-1.5">
                              {evidence.missing_required_skills.map((sk) => (
                                <button
                                  key={`req-${sk}`}
                                  type="button"
                                  onClick={() =>
                                    handleJumpToSkillOrGate(
                                      sk,
                                      "missing",
                                      (sp) => sp.label.toLowerCase() === sk.toLowerCase(),
                                    )
                                  }
                                  onMouseEnter={() =>
                                    setHoveredSkill({ term: sk, kind: "missing" })
                                  }
                                  onMouseLeave={() => setHoveredSkill(null)}
                                  className={cn(
                                    "px-2.5 py-1 rounded-lg text-xs font-medium bg-amber-50 text-amber-800 border border-amber-200 hover:bg-amber-100 transition-all active:scale-[0.97]",
                                    (activeTerm === sk || hoveredSkill?.term === sk) &&
                                      "ring-2 ring-amber-400/70 bg-amber-100",
                                  )}
                                >
                                  待补 {sk}
                                </button>
                              ))}
                              {evidence.missing_preferred_skills.map((sk) => (
                                <button
                                  key={`pref-${sk}`}
                                  type="button"
                                  onClick={() =>
                                    handleJumpToSkillOrGate(
                                      sk,
                                      "missing",
                                      (sp) => sp.label.toLowerCase() === sk.toLowerCase(),
                                    )
                                  }
                                  onMouseEnter={() =>
                                    setHoveredSkill({ term: sk, kind: "missing" })
                                  }
                                  onMouseLeave={() => setHoveredSkill(null)}
                                  className={cn(
                                    "px-2.5 py-1 rounded-lg text-xs font-medium bg-slate-100 text-slate-600 border border-hairline hover:bg-amber-50 hover:text-amber-900 hover:border-amber-200 transition-all active:scale-[0.97]",
                                    (activeTerm === sk || hoveredSkill?.term === sk) &&
                                      "ring-2 ring-amber-400/60 bg-amber-50 text-amber-900",
                                  )}
                                >
                                  + {sk}
                                </button>
                              ))}
                            </div>
                          </div>
                        )}
                      </section>
                    </aside>
                  )}

                  {/* Right column: independent scroll with JD original text, resume matches, editable apply */}
                  <section
                    ref={scrollContainerRef}
                    className="w-full lg:h-full lg:min-h-0 lg:overflow-y-auto lg:pr-1.5 flex flex-col gap-4 min-w-0"
                  >
                    {/* JD source text with highlights */}
                    <div className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-3.5">
                      <div className="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-slate-100">
                        <div className="flex flex-col gap-0.5">
                          <h3 className="text-sm font-semibold text-slate-900">
                            岗位原文与匹配依据
                          </h3>
                          <p className="text-[11px] text-slate-500">
                            高亮内容直接定位自招聘公告原文，点击左侧技能标签可平滑定位并循环跳转
                          </p>
                        </div>
                        {evidence && (
                          <div className="flex items-center gap-3 text-[11px]">
                            <span className="inline-flex items-center gap-1 text-emerald-700">
                              <span className="w-2.5 h-2.5 rounded-sm bg-emerald-200 border border-emerald-400" />
                              简历已命中
                            </span>
                            <span className="inline-flex items-center gap-1 text-amber-800">
                              <span className="w-2.5 h-2.5 rounded-sm bg-amber-200 border border-amber-400" />
                              待补齐 / 需确认
                            </span>
                          </div>
                        )}
                      </div>

                      <div className="flex flex-col gap-2.5">
                        {jdChunksToRender.map((ch) => {
                          const parsedLines = parseCleanJdLines(ch.text);
                          const isFocused = focusedClauseId === ch.chunk_id;
                          const isHoveredMatch = matchingClauseIdsForHover.has(ch.chunk_id);
                          const highlightKind =
                            effectiveSkillFocus?.kind ?? focusedClauseKind;

                          return (
                            <div
                              key={ch.chunk_id}
                              data-clause-id={ch.chunk_id}
                              ref={(node) => {
                                if (node) clauseRefs.current.set(ch.chunk_id, node);
                                else clauseRefs.current.delete(ch.chunk_id);
                              }}
                              className={cn(
                                "p-3.5 rounded-xl border text-[13px] leading-7 text-slate-800 break-words transition-all duration-200",
                                isFocused
                                  ? focusedClauseKind === "matched"
                                    ? "bg-emerald-50/55 border-emerald-400 ring-2 ring-emerald-300/60 shadow-sm"
                                    : "bg-amber-50/60 border-amber-400 ring-2 ring-amber-300/60 shadow-sm"
                                  : isHoveredMatch
                                    ? highlightKind === "matched"
                                      ? "bg-emerald-50/35 border-emerald-300"
                                      : "bg-amber-50/40 border-amber-300"
                                    : "bg-[#F9FAFB] border-[#EAEEF2]",
                              )}
                            >
                              {parsedLines.map((ln, lineIdx) =>
                                ln.isHeading ? (
                                  <div
                                    key={`${ch.chunk_id}-h-${lineIdx}`}
                                    className={cn(
                                      "flex items-center gap-2 font-semibold text-slate-900 tracking-tight",
                                      lineIdx > 0 && "mt-2",
                                      ln.headingLevel <= 2 ? "text-[14px]" : "text-[13px]",
                                    )}
                                  >
                                    <span className="w-1 h-3.5 rounded-full bg-emerald-500 shrink-0" />
                                    <span>
                                      {renderInlineHighlightedText(
                                        ln.cleanText,
                                        activeSkillRegex,
                                        effectiveSkillFocus?.kind ?? null,
                                        staticSkillHighlightMeta.regex,
                                        staticSkillHighlightMeta.map,
                                        `${ch.chunk_id}-hl-${lineIdx}`,
                                      )}
                                    </span>
                                  </div>
                                ) : (
                                  <div
                                    key={`${ch.chunk_id}-p-${lineIdx}`}
                                    className="whitespace-pre-wrap"
                                  >
                                    {renderInlineHighlightedText(
                                      ln.cleanText,
                                      activeSkillRegex,
                                      effectiveSkillFocus?.kind ?? null,
                                      staticSkillHighlightMeta.regex,
                                      staticSkillHighlightMeta.map,
                                      `${ch.chunk_id}-pl-${lineIdx}`,
                                    )}
                                  </div>
                                ),
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>

                    {/* Matched anonymized resume excerpts */}
                    {evidence && evidence.resume_chunks.length > 0 && (
                      <div className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <h3 className="text-sm font-semibold text-slate-900">
                              你的简历亮点对应
                            </h3>
                            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-slate-100 text-[11px] text-slate-600">
                              <ShieldCheck className="h-3 w-3 text-emerald-600" />
                              已隐藏个人隐私
                            </span>
                          </div>
                          <button
                            type="button"
                            onClick={() =>
                              onAskCopilot({
                                jobId: evidence.job_id,
                                jobTitle: evidence.title,
                                prompt: "针对这个岗位，帮我基于原简历优化一段最相关的项目经历描述",
                              })
                            }
                            className="inline-flex items-center gap-1 px-3 py-1 rounded-lg text-xs font-medium text-emerald-800 bg-emerald-50 border border-emerald-200 hover:bg-mint-500/20 transition-colors active:scale-[0.98]"
                          >
                            <Sparkles className="h-3 w-3" />
                            <span>针对此岗位优化这段描述</span>
                          </button>
                        </div>

                        <div className="flex flex-col gap-2">
                          {evidence.resume_chunks.slice(0, 4).map((rc) => (
                            <div
                              key={rc.chunk_id}
                              className="p-3.5 rounded-xl bg-[#F9FAFB] border border-[#EAEEF2] flex flex-col gap-1.5 text-xs"
                            >
                              {rc.matched_terms.length > 0 && (
                                <div className="flex flex-wrap gap-1">
                                  {rc.matched_terms.slice(0, 5).map((term) => (
                                    <span
                                      key={term}
                                      className="px-2 py-0.5 rounded bg-mint-50 text-ink-800 text-[10px] font-medium"
                                    >
                                      匹配 {term}
                                    </span>
                                  ))}
                                </div>
                              )}
                              <p className="text-slate-700 leading-relaxed">{rc.text}</p>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* Apply channels & online editable email composer */}
                    <div
                      ref={applySectionRef}
                      className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-4"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-2">
                          <h3 className="text-sm font-semibold text-slate-900">去投递</h3>
                          <span className="text-xs text-slate-500">
                            已为你整理公告中的官方投递入口
                          </span>
                        </div>
                        {deliveryContact.contact_name && (
                          <span className="text-[11px] text-emerald-700 bg-mint-50 px-2.5 py-0.5 rounded-full">
                            已本地填充：{deliveryContact.contact_name}
                          </span>
                        )}
                      </div>

                      {/* Official application URLs */}
                      {applyChannels.apply_urls.length > 0 && (
                        <div className="flex flex-col gap-2">
                          {applyChannels.apply_urls.map((url) => (
                            <div
                              key={url}
                              className="p-3 rounded-xl bg-[#F9FAFB] border border-[#EAEEF2] flex items-center justify-between gap-3"
                            >
                              <div className="flex items-center gap-2.5 min-w-0">
                                <span className="px-2 py-0.5 rounded-md text-[11px] font-medium bg-mint-50 text-ink-800 shrink-0">
                                  官网网申
                                </span>
                                <span className="text-xs text-slate-800 truncate">{url}</span>
                              </div>
                              <a
                                href={url}
                                target="_blank"
                                rel="noreferrer"
                                className="shrink-0 h-8 px-4 rounded-lg bg-mint-500 hover:bg-mint-600 text-ink-900 text-xs font-semibold inline-flex items-center gap-1 transition-all active:scale-[0.98]"
                              >
                                <span>前往网申</span>
                                <ExternalLink className="h-3 w-3" />
                              </a>
                            </div>
                          ))}
                        </div>
                      )}

                      {/* Editable HR email composer */}
                      <div className="p-4 rounded-xl bg-[#F9FAFB] border border-[#E5E7EB] flex flex-col gap-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="px-2.5 py-1 rounded-md text-xs font-medium bg-white border border-[#E5E7EB] text-slate-700 inline-flex items-center gap-1">
                              <Mail className="h-3 w-3 text-slate-500" />
                              <span>HR 邮箱投递</span>
                            </span>
                            {applyChannels.apply_emails.length > 1 && (
                              <div className="flex items-center gap-1">
                                {applyChannels.apply_emails.map((em) => (
                                  <button
                                    key={em}
                                    type="button"
                                    onClick={() => setMailTo(em)}
                                    className={cn(
                                      "px-2 py-0.5 rounded-full text-[10px] border transition-colors",
                                      mailTo === em
                                        ? "bg-mint-50 border-mint-500 text-ink-800 font-medium"
                                        : "bg-white border-hairline text-slate-500 hover:text-slate-800",
                                    )}
                                  >
                                    {em}
                                  </button>
                                ))}
                              </div>
                            )}
                          </div>
                          <div className="flex items-center gap-2">
                            <span className="px-2 py-0.5 rounded-full text-[11px] bg-white border border-[#E5E7EB] text-slate-500">
                              可自由编辑
                            </span>
                            <button
                              type="button"
                              onClick={handleRestoreDraft}
                              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg text-[11px] font-medium text-slate-600 bg-white border border-[#E5E7EB] hover:bg-slate-100 transition-colors"
                            >
                              <RotateCcw className="h-3 w-3" />
                              <span>恢复 AI 初稿</span>
                            </button>
                          </div>
                        </div>

                        <div className="grid grid-cols-1 sm:grid-cols-12 gap-2.5 text-xs">
                          <div className="sm:col-span-4 flex flex-col gap-1">
                            <label className="text-[11px] text-slate-500">收件人邮箱</label>
                            <Input
                              value={mailTo}
                              onChange={(e) => setMailTo(e.target.value)}
                              placeholder="hr@company.com"
                              className="h-9 text-xs"
                            />
                          </div>
                          <div className="sm:col-span-8 flex flex-col gap-1">
                            <label className="text-[11px] text-slate-500">邮件主题</label>
                            <Input
                              value={mailSubject}
                              onChange={(e) => setMailSubject(e.target.value)}
                              placeholder="应聘岗位 - 姓名 - 学校届别"
                              className="h-9 text-xs"
                            />
                          </div>
                        </div>

                        <div className="flex flex-col gap-1">
                          <div className="flex items-center justify-between text-[11px] text-slate-500">
                            <label>邮件 / 自荐信正文</label>
                            <span>
                              {mailBody.length} 字
                              {draftSavedHint ? " · 草稿已自动暂存本地" : ""}
                            </span>
                          </div>
                          <Textarea
                            value={mailBody}
                            onChange={(e) => setMailBody(e.target.value)}
                            rows={6}
                            className="text-xs leading-relaxed"
                          />
                        </div>
                      </div>

                      {/* Unified bottom apply actions */}
                      <div className="pt-2 border-t border-slate-100 flex flex-wrap items-center justify-between gap-3">
                        <div className="flex flex-wrap items-center gap-3 text-xs">
                          {applyChannels.source_urls.slice(0, 1).map((srcUrl) => (
                            <a
                              key={srcUrl}
                              href={srcUrl}
                              target="_blank"
                              rel="noreferrer"
                              className="text-slate-500 hover:text-slate-900 inline-flex items-center gap-1"
                            >
                              <span>查看招聘原公告</span>
                              <ExternalLink className="h-3 w-3" />
                            </a>
                          ))}
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <Button
                            size="sm"
                            onClick={() => void handleCopyFullBody()}
                            className="h-9 px-4 active:scale-[0.98]"
                          >
                            {copiedBody ? (
                              <>
                                <Check className="h-3.5 w-3.5" />
                                <span>已复制</span>
                              </>
                            ) : (
                              <>
                                <Copy className="h-3.5 w-3.5" />
                                <span>复制完整正文</span>
                              </>
                            )}
                          </Button>
                          <Button
                            variant="outline"
                            size="sm"
                            onClick={() => void handleOpenMailClient()}
                            className="h-9 px-3.5 active:scale-[0.98]"
                          >
                            <Mail className="h-3.5 w-3.5" />
                            <span>唤起本机邮箱</span>
                          </Button>
                          <Button
                            variant="dark"
                            size="sm"
                            disabled={applied}
                            onClick={() => void handleMarkApplied()}
                            className="h-9 px-4 active:scale-[0.98]"
                          >
                            <Check className="h-3.5 w-3.5" />
                            <span>{applied ? "已标记投递" : "标记为已投递"}</span>
                          </Button>
                        </div>
                      </div>
                    </div>
                  </section>
                </div>
              )}
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
