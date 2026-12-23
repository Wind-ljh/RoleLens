import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { motion, useReducedMotion } from "framer-motion";
import {
  Check,
  KeyRound,
  Lock,
  Mail,
  MapPin,
  ShieldCheck,
  Sparkles,
  User,
} from "lucide-react";

import type { AuthTokenResponse, EmailCodePurpose } from "@/types/api";
import { api, formatAuthError } from "@/lib/api";
import { EASE_OUT_EXPO } from "@/lib/motion";
import { BrandLogo } from "@/components/BrandLogo";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

const DEMO_EMAIL = "demo@jobpilot.edu.cn";
const DEMO_PASSWORD = "Demo123456";
const MIN_PASSWORD_LENGTH = 6;

type AuthView = "login" | "register" | "reset";
type LoginMethod = "password" | "code";

export interface AuthPageProps {
  initialMode?: "login" | "register";
  onAuthenticated: (res: AuthTokenResponse) => void;
}

const HIGHLIGHTS: ReadonlyArray<{
  icon: typeof ShieldCheck;
  title: string;
  desc: string;
}> = [
  {
    icon: Check,
    title: "双端原文证据",
    desc: "岗位要求与简历片段逐句对应，投递更有底气",
  },
  {
    icon: ShieldCheck,
    title: "隐私出域脱敏",
    desc: "姓名、手机与邮箱本地隐藏，名片仅在本地回填",
  },
  {
    icon: Sparkles,
    title: "真实面经与每日免费体验",
    desc: "每日赠 1 次高级体验，分享真题得点数",
  },
];

function PreviewRing({ score }: { score: number }) {
  const radius = 32;
  const circumference = 2 * Math.PI * radius;
  const offset = circumference * (1 - score / 100);
  return (
    <div className="relative w-20 h-20 flex items-center justify-center">
      <svg className="w-20 h-20 -rotate-90" viewBox="0 0 80 80">
        <defs>
          <linearGradient id="authPreviewMintGrad" x1="0%" y1="0%" x2="100%" y2="100%">
            <stop offset="0%" stopColor="#00E599" />
            <stop offset="100%" stopColor="#22D3EE" />
          </linearGradient>
        </defs>
        <circle
          cx="40"
          cy="40"
          r={radius}
          fill="none"
          stroke="rgba(255,255,255,0.14)"
          strokeWidth="6"
        />
        <circle
          cx="40"
          cy="40"
          r={radius}
          fill="none"
          stroke="url(#authPreviewMintGrad)"
          strokeWidth="6"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={offset}
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-xl font-bold text-white leading-none">{score}</span>
        <span className="text-[9px] text-emerald-200/90 mt-0.5">匹配参考</span>
      </div>
    </div>
  );
}

export function AuthPage({
  initialMode = "login",
  onAuthenticated,
}: AuthPageProps) {
  const navigate = useNavigate();
  const reduced = useReducedMotion();

  const [view, setView] = useState<AuthView>(initialMode);
  const [loginMethod, setLoginMethod] = useState<LoginMethod>("password");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [nickname, setNickname] = useState("");
  const [code, setCode] = useState("");
  const [rememberMe, setRememberMe] = useState(true);

  const [sendingCode, setSendingCode] = useState(false);
  const [cooldown, setCooldown] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [infoMsg, setInfoMsg] = useState<string | null>(null);
  const [initialCredits, setInitialCredits] = useState<number>(10);

  useEffect(() => {
    let cancelled = false;
    api
      .getCreditsPolicy()
      .then((res) => {
        if (!cancelled && typeof res.initial_credits === "number") {
          setInitialCredits(res.initial_credits);
        }
      })
      .catch(() => {
        // Fallback to default 10 silently
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    setView(initialMode);
    setErrorMsg(null);
    setInfoMsg(null);
  }, [initialMode]);

  useEffect(() => {
    if (cooldown <= 0) return;
    const timer = window.setInterval(() => {
      setCooldown((prev) => (prev > 1 ? prev - 1 : 0));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [cooldown]);

  const switchView = (next: AuthView) => {
    setView(next);
    setErrorMsg(null);
    setInfoMsg(null);
    setCode("");
    if (next === "login" || next === "register") {
      navigate(next === "login" ? "/login" : "/register", { replace: true });
    }
  };

  const handleFillDemo = () => {
    setView("login");
    setLoginMethod("password");
    setEmail(DEMO_EMAIL);
    setPassword(DEMO_PASSWORD);
    setErrorMsg(null);
    setInfoMsg(null);
  };

  const currentCodePurpose: EmailCodePurpose | null =
    view === "register"
      ? "register"
      : view === "reset"
        ? "reset_password"
        : view === "login" && loginMethod === "code"
          ? "login"
          : null;

  const handleSendCode = async () => {
    if (!currentCodePurpose) return;
    const cleanedEmail = email.trim().toLowerCase();
    if (!cleanedEmail || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(cleanedEmail)) {
      setErrorMsg("请输入有效的邮箱地址。");
      setInfoMsg(null);
      return;
    }

    setSendingCode(true);
    setErrorMsg(null);
    setInfoMsg(null);
    try {
      const res = await api.sendCode({
        email: cleanedEmail,
        purpose: currentCodePurpose,
      });
      setCooldown(res.cooldown_seconds || 60);
      setInfoMsg(res.message || "验证码已发送，请查收邮箱（5 分钟内有效）。");
    } catch (err) {
      setErrorMsg(
        formatAuthError(err, currentCodePurpose === "register" ? "register" : "login"),
      );
    } finally {
      setSendingCode(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanedEmail = email.trim().toLowerCase();
    if (!cleanedEmail || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(cleanedEmail)) {
      setErrorMsg("请输入有效的邮箱地址。");
      return;
    }

    setSubmitting(true);
    setErrorMsg(null);
    setInfoMsg(null);
    try {
      if (view === "register") {
        if (code.trim().length !== 6) {
          setErrorMsg("请输入 6 位邮箱验证码。");
          setSubmitting(false);
          return;
        }
        if (password.length < MIN_PASSWORD_LENGTH) {
          setErrorMsg(`密码长度需至少 ${MIN_PASSWORD_LENGTH} 位字符。`);
          setSubmitting(false);
          return;
        }
        const res = await api.register({
          email: cleanedEmail,
          password,
          code: code.trim(),
          nickname: nickname.trim() || undefined,
          remember_me: rememberMe,
        });
        onAuthenticated(res);
        return;
      }

      if (view === "reset") {
        if (code.trim().length !== 6) {
          setErrorMsg("请输入 6 位邮箱验证码。");
          setSubmitting(false);
          return;
        }
        if (password.length < MIN_PASSWORD_LENGTH) {
          setErrorMsg(`新密码长度需至少 ${MIN_PASSWORD_LENGTH} 位字符。`);
          setSubmitting(false);
          return;
        }
        const res = await api.resetPassword({
          email: cleanedEmail,
          code: code.trim(),
          new_password: password,
        });
        setPassword("");
        setCode("");
        setView("login");
        setLoginMethod("password");
        setInfoMsg(res.message || "密码已重置，请使用新密码重新登录。");
        return;
      }

      // Login view
      if (loginMethod === "code") {
        if (code.trim().length !== 6) {
          setErrorMsg("请输入 6 位邮箱验证码。");
          setSubmitting(false);
          return;
        }
        const res = await api.loginWithCode({
          email: cleanedEmail,
          code: code.trim(),
          remember_me: rememberMe,
        });
        onAuthenticated(res);
        return;
      }

      if (password.length === 0) {
        setErrorMsg("请输入密码。");
        setSubmitting(false);
        return;
      }
      const res = await api.login({
        email: cleanedEmail,
        password,
        remember_me: rememberMe,
      });
      onAuthenticated(res);
    } catch (err) {
      setErrorMsg(formatAuthError(err, view === "register" ? "register" : "login"));
    } finally {
      setSubmitting(false);
    }
  };

  const isDuplicateEmailError =
    view === "register" && Boolean(errorMsg?.includes("已注册"));

  const headingTitle =
    view === "register"
      ? "创建你的专属求职空间"
      : view === "reset"
        ? "通过邮箱重置密码"
        : "登录你的求职工作台";

  const headingSubtitle =
    view === "register"
      ? "完成邮箱验证，3 步快速定制你的专属岗位推荐。"
      : view === "reset"
        ? "输入注册邮箱与 6 位验证码即可设置新密码，重置后旧设备将需重新登录。"
        : "简历、求职偏好、投递名片与点数额度均独立保存，跨设备登录自动同步。";

  const needsCodeInput =
    view === "register" ||
    view === "reset" ||
    (view === "login" && loginMethod === "code");

  const needsPasswordInput =
    view === "register" ||
    view === "reset" ||
    (view === "login" && loginMethod === "password");

  return (
    <div className="min-h-[100dvh] w-full grid grid-cols-1 lg:grid-cols-12 bg-white overflow-x-hidden">
      {/* Left 7 columns: Brand Showcase & Miniature Product Preview (compact header on mobile) */}
      <section className="lg:col-span-7 relative overflow-hidden bg-gradient-to-br from-[#E6FFF5] via-[#EBF8FF] to-[#F7F8FA] border-b lg:border-b-0 lg:border-r border-[#E5E7EB] px-5 py-4 sm:px-10 sm:py-5 lg:px-16 lg:py-12 flex flex-col justify-between gap-0 lg:gap-10">
        {/* Subtle hairline grid overlay */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 opacity-45"
          style={{
            backgroundImage:
              "linear-gradient(to right, rgba(15,23,42,0.04) 1px, transparent 1px), linear-gradient(to bottom, rgba(15,23,42,0.04) 1px, transparent 1px)",
            backgroundSize: "40px 40px",
          }}
        />

        {/* Brand top bar */}
        <div className="relative z-10 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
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
              <span className="text-[11px] text-[#063D32]/80 mt-1">
                照见简历与岗位的真实匹配
              </span>
            </div>
          </div>
          <span className="hidden sm:inline-flex items-center px-3 py-1 rounded-full bg-white/80 border border-emerald-200/80 text-[11px] font-medium text-[#063D32]">
            有据可查，拒绝编造
          </span>
        </div>

        {/* Center headline + miniature static preview card (desktop lg+ only so form is above the fold on mobile) */}
        <div className="hidden lg:flex relative z-10 flex-col gap-7 max-w-[580px]">
          <motion.div
            initial={reduced ? { opacity: 0 } : { opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.35, ease: EASE_OUT_EXPO }}
            className="flex flex-col gap-3"
          >
            <h1 className="text-3xl sm:text-4xl font-bold tracking-tight text-[#031A16] leading-tight">
              照见简历与岗位的
              <br />
              真实匹配。
            </h1>
            <p className="text-sm text-slate-600 leading-relaxed max-w-[500px]">
              聚合真实高校校招与公开实习岗位，自动对照你的简历拆解亮点、短板与基本条件，并提供防编造的改写建议与面试突击包。
            </p>
          </motion.div>

          {/* Miniature Jobright x Linear product preview card */}
          <motion.div
            initial={reduced ? { opacity: 0 } : { opacity: 0, y: 18 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.45, delay: 0.08, ease: EASE_OUT_EXPO }}
            className="flex flex-col gap-3"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-white border border-emerald-200/90 text-[11px] font-semibold text-[#063D32] shadow-sm">
                <Check className="h-3 w-3 text-emerald-600" />
                原文证据高亮可查
              </span>
              <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-white border border-[#E5E7EB] text-[11px] font-semibold text-slate-700 shadow-sm">
                <Sparkles className="h-3 w-3 text-emerald-600" />
                防编造简历改写
              </span>
            </div>

            <div className="rounded-2xl bg-white border border-[#E5E7EB] p-4 sm:p-5 shadow-sm flex flex-col sm:flex-row items-stretch justify-between gap-4">
              <div className="flex-1 flex flex-col justify-between gap-3 min-w-0">
                <div className="flex items-start gap-3">
                  <div className="w-11 h-11 rounded-xl bg-gradient-to-br from-emerald-500 to-teal-600 text-white font-bold text-sm flex items-center justify-center shrink-0">
                    星辰
                  </div>
                  <div className="min-w-0 flex flex-col gap-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-800 text-[10px] font-medium">
                        2 天前发布
                      </span>
                      <span className="text-[11px] text-slate-500">星辰智能科技</span>
                    </div>
                    <div className="text-sm font-bold text-slate-900 truncate">
                      AI 应用开发实习生（大模型方向）
                    </div>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-slate-500">
                  <span className="inline-flex items-center gap-1">
                    <MapPin className="h-3 w-3 text-slate-400" />
                    重庆 · 实习
                  </span>
                  <span>本科 / 硕士 · 2027 届</span>
                </div>

                <div className="flex flex-wrap gap-1.5">
                  {["Python", "FastAPI", "检索增强"].map((tag) => (
                    <span
                      key={tag}
                      className="px-2.5 py-0.5 rounded-full bg-[#F7F8FA] border border-[#E5E7EB] text-[10px] font-medium text-slate-700"
                    >
                      {tag}
                    </span>
                  ))}
                  <span className="px-2.5 py-0.5 rounded-full bg-emerald-50 border border-emerald-200/80 text-[10px] font-medium text-emerald-800">
                    ✓ 已对齐 3 项核心技能
                  </span>
                </div>
              </div>

              <div className="sm:w-[152px] shrink-0 rounded-xl bg-gradient-to-br from-[#031A16] to-[#063D32] px-4 py-3.5 flex flex-col items-center justify-center gap-2 text-center">
                <PreviewRing score={88} />
                <span className="text-xs font-semibold text-white">高度匹配</span>
                <div className="w-full pt-2 border-t border-white/15 text-[10px] text-emerald-200 font-medium">
                  ✓ 学历/届别符合
                </div>
              </div>
            </div>
          </motion.div>
        </div>

        {/* Bottom 3 minimalist highlights (desktop lg+ only) */}
        <div className="hidden lg:grid relative z-10 grid-cols-1 sm:grid-cols-3 gap-4 pt-6 border-t border-slate-900/10">
          {HIGHLIGHTS.map((item) => {
            const Icon = item.icon;
            return (
              <div key={item.title} className="flex flex-col gap-1.5">
                <div className="flex items-center gap-1.5 text-xs font-semibold text-[#031A16]">
                  <span className="w-5 h-5 rounded-md bg-white border border-emerald-200/80 flex items-center justify-center shrink-0">
                    <Icon className="h-3 w-3 text-emerald-600" />
                  </span>
                  <span>{item.title}</span>
                </div>
                <p className="text-[11px] text-slate-600 leading-relaxed">
                  {item.desc}
                </p>
              </div>
            );
          })}
        </div>
      </section>

      {/* Right 5 columns: Clean White Auth Card */}
      <section className="lg:col-span-5 bg-white flex items-start lg:items-center justify-center px-5 py-6 sm:px-10 sm:py-10 pb-[max(1.5rem,env(safe-area-inset-bottom))]">
        <motion.div
          initial={reduced ? { opacity: 0 } : { opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.28, ease: EASE_OUT_EXPO }}
          className="w-full max-w-[420px] flex flex-col gap-5"
        >
          <div className="flex flex-col gap-1.5">
            <h2 className="text-xl font-bold text-slate-900 tracking-tight">
              {headingTitle}
            </h2>
            <p className="text-xs text-slate-500 leading-relaxed">
              {headingSubtitle}
            </p>
          </div>

          <div className="rounded-2xl border border-[#E5E7EB] bg-white p-6 flex flex-col gap-4">
            {/* Mode toggle */}
            {view !== "reset" ? (
              <div className="grid grid-cols-2 p-1 rounded-xl bg-[#F7F8FA] border border-[#E5E7EB] text-xs font-medium">
                <button
                  type="button"
                  onClick={() => switchView("login")}
                  className={cn(
                    "py-2 rounded-lg transition-all border",
                    view === "login"
                      ? "bg-white text-slate-900 font-semibold border-[#E5E7EB] shadow-sm"
                      : "border-transparent text-slate-500 hover:text-slate-800",
                  )}
                >
                  账号登录
                </button>
                <button
                  type="button"
                  onClick={() => switchView("register")}
                  className={cn(
                    "py-2 rounded-lg transition-all border",
                    view === "register"
                      ? "bg-white text-slate-900 font-semibold border-[#E5E7EB] shadow-sm"
                      : "border-transparent text-slate-500 hover:text-slate-800",
                  )}
                >
                  新用户注册
                </button>
              </div>
            ) : (
              <div className="flex items-center justify-between text-xs pb-2 border-b border-[#E5E7EB]">
                <span className="font-semibold text-slate-800">重置登录密码</span>
                <button
                  type="button"
                  onClick={() => switchView("login")}
                  className="text-emerald-700 font-medium hover:underline"
                >
                  ← 返回登录
                </button>
              </div>
            )}

            {/* Login method lightweight switch */}
            {view === "login" && (
              <div className="flex items-center justify-between text-[11px] -mt-1">
                <div className="inline-flex items-center gap-3">
                  <button
                    type="button"
                    onClick={() => {
                      setLoginMethod("password");
                      setErrorMsg(null);
                      setInfoMsg(null);
                    }}
                    className={cn(
                      "transition-colors",
                      loginMethod === "password"
                        ? "font-semibold text-[#031A16] underline decoration-[#00E599] decoration-2 underline-offset-4"
                        : "text-slate-500 hover:text-slate-800",
                    )}
                  >
                    密码登录
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setLoginMethod("code");
                      setErrorMsg(null);
                      setInfoMsg(null);
                    }}
                    className={cn(
                      "transition-colors",
                      loginMethod === "code"
                        ? "font-semibold text-[#031A16] underline decoration-[#00E599] decoration-2 underline-offset-4"
                        : "text-slate-500 hover:text-slate-800",
                    )}
                  >
                    验证码登录
                  </button>
                </div>
                <button
                  type="button"
                  onClick={() => switchView("reset")}
                  className="text-slate-500 hover:text-emerald-700 hover:underline"
                >
                  忘记密码？
                </button>
              </div>
            )}

            {/* Form */}
            <form onSubmit={(e) => void handleSubmit(e)} className="flex flex-col gap-3.5">
              {view === "register" && (
                <div className="flex flex-col gap-1.5">
                  <label htmlFor="auth-nickname" className="text-xs font-medium text-slate-700">
                    昵称（选填）
                  </label>
                  <div className="relative">
                    <User className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400" />
                    <Input
                      id="auth-nickname"
                      value={nickname}
                      onChange={(e) => setNickname(e.target.value)}
                      placeholder="例如：林同学（留空将自动取邮箱前缀）"
                      className="pl-9 h-10 text-xs bg-[#F7F8FA]"
                    />
                  </div>
                </div>
              )}

              <div className="flex flex-col gap-1.5">
                <label htmlFor="auth-email" className="text-xs font-medium text-slate-700">邮箱</label>
                <div className="relative">
                  <Mail className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400" />
                  <Input
                    id="auth-email"
                    type="email"
                    autoComplete="email"
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder="请输入邮箱地址"
                    className="pl-9 h-10 text-xs bg-[#F7F8FA]"
                  />
                </div>
                {view === "register" && (
                  <p className="text-[11px] text-slate-500">
                    支持 QQ / 163 / Outlook / Gmail 及高校 .edu.cn 邮箱
                  </p>
                )}
              </div>

              {needsCodeInput && (
                <div className="flex flex-col gap-1.5">
                  <label htmlFor="auth-code" className="text-xs font-medium text-slate-700">
                    邮箱验证码
                  </label>
                  <div className="flex items-center gap-2">
                    <div className="relative flex-1">
                      <KeyRound className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400" />
                      <Input
                        id="auth-code"
                        inputMode="numeric"
                        maxLength={6}
                        value={code}
                        onChange={(e) =>
                          setCode(e.target.value.replace(/\D/g, "").slice(0, 6))
                        }
                        placeholder="6 位数字验证码"
                        className="pl-9 h-10 text-xs bg-[#F7F8FA] tracking-widest"
                      />
                    </div>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={sendingCode || cooldown > 0}
                      onClick={() => void handleSendCode()}
                      className="h-10 px-3.5 text-xs shrink-0 whitespace-nowrap bg-white"
                    >
                      {sendingCode
                        ? "发送中…"
                        : cooldown > 0
                          ? `${cooldown}s 后重试`
                          : "获取验证码"}
                    </Button>
                  </div>
                </div>
              )}

              {needsPasswordInput && (
                <div className="flex flex-col gap-1.5">
                  <label htmlFor="auth-password" className="text-xs font-medium text-slate-700">
                    {view === "reset" ? "新密码" : "密码"}
                  </label>
                  <div className="relative">
                    <Lock className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400" />
                    <Input
                      id="auth-password"
                      type="password"
                      autoComplete={
                        view === "login" ? "current-password" : "new-password"
                      }
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder={
                        view === "login"
                          ? "请输入密码"
                          : `至少 ${MIN_PASSWORD_LENGTH} 位字符`
                      }
                      className="pl-9 h-10 text-xs bg-[#F7F8FA]"
                    />
                  </div>
                  {(view === "register" || view === "reset") && (
                    <p className="text-[11px] text-slate-500">
                      至少 {MIN_PASSWORD_LENGTH} 位字符，建议包含字母与数字
                    </p>
                  )}
                </div>
              )}

              {view !== "reset" && (
                <button
                  type="button"
                  role="checkbox"
                  aria-checked={rememberMe}
                  onClick={() => setRememberMe((prev) => !prev)}
                  className="inline-flex items-center gap-2 py-1 text-[11px] text-slate-600 select-none w-fit"
                >
                  <span
                    className={cn(
                      "w-4 h-4 rounded flex items-center justify-center border transition-colors shrink-0",
                      rememberMe
                        ? "bg-[#00E599] border-[#00E599] text-[#031A16]"
                        : "bg-white border-slate-300",
                    )}
                  >
                    {rememberMe && <Check className="h-3 w-3 stroke-[3]" />}
                  </span>
                  <span>本机 30 天内免登录</span>
                </button>
              )}

              {infoMsg && (
                <div className="px-3.5 py-2.5 rounded-xl bg-mint-50 border border-emerald-200 text-xs text-ink-900">
                  {infoMsg}
                </div>
              )}

              {errorMsg && (
                <div className="px-3.5 py-2.5 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-800 flex flex-wrap items-center justify-between gap-2">
                  <span>{errorMsg}</span>
                  {isDuplicateEmailError && (
                    <button
                      type="button"
                      onClick={() => switchView("login")}
                      className="font-semibold text-emerald-700 hover:underline shrink-0"
                    >
                      直接去登录 →
                    </button>
                  )}
                </div>
              )}

              <Button
                type="submit"
                disabled={submitting}
                className="h-11 sm:h-10 text-xs font-bold mt-0.5 active:scale-[0.98]"
              >
                {submitting
                  ? view === "register"
                    ? "注册中…"
                    : view === "reset"
                      ? "重置中…"
                      : "登录中…"
                  : view === "register"
                    ? "注册并开始匹配"
                    : view === "reset"
                      ? "确认重置密码"
                      : "进入求职工作台"}
              </Button>
              {view === "register" && (
                <p className="text-[11px] text-slate-400 leading-relaxed text-center pt-0.5">
                  职镜目前处于免费公测期，注册即赠 {initialCredits}{" "}
                  初始体验点数（浏览根据简历智能推荐排序的岗位、匹配亮点高亮等功能完全免费，仅 AI 问答、深度诊断与模拟面试按次消耗）。
                </p>
              )}
            </form>

            <div className="pt-3.5 border-t border-[#E5E7EB] flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
              {view === "register" ? (
                <span>已享每日免费高级体验</span>
              ) : (
                <span>新用户默认赠 {initialCredits} 点数 + 每日 1 次免费高级体验</span>
              )}
              <button
                type="button"
                onClick={handleFillDemo}
                className="inline-flex items-center gap-1 font-medium text-emerald-700 hover:underline shrink-0"
              >
                <Sparkles className="h-3 w-3" />
                <span>使用演示账号填充</span>
              </button>
            </div>
          </div>

          <p className="text-[11px] text-slate-400 text-center">
            登录即表示你已知悉：你的简历联系方式会在本地自动隐藏后再进行智能分析。
          </p>
        </motion.div>
      </section>
    </div>
  );
}
