import { Component, lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import {
  BrowserRouter,
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from "react-router-dom";
import { MotionConfig } from "framer-motion";

import type {
  AuthMeResponse,
  AuthTokenResponse,
  CopilotActionType,
  CreditsPolicyResponse,
  QuotaEventPayload,
  ResumeDetail,
  ResumeSummary,
  SearchContextPatch,
  UserProfile,
} from "@/types/api";
import { api, setUnauthorizedHandler } from "@/lib/api";
import {
  clearAuthToken,
  clearDeliveryContact,
  loadAuthToken,
  saveAuthToken,
} from "@/lib/storage";
import { ToastProvider } from "@/components/ui/toast";
import { AppLayout } from "@/components/AppLayout";
import { OnboardingFlow } from "@/components/OnboardingFlow";
import { AuthPage } from "@/pages/AuthPage";
import { Skeleton } from "@/components/ui/skeleton";
import { usePageViewTracker } from "@/hooks/usePageViewTracker";
import type { CopilotContext } from "@/components/CopilotDrawer";
import { SubmitQuestionModal } from "@/components/SubmitQuestionModal";
import { FeedbackModal } from "@/components/FeedbackModal";
import { NewUserGuideModal } from "@/components/NewUserGuideModal";
import { CreditsInfoDialog } from "@/components/CreditsInfoDialog";
import { InsufficientCreditsModal } from "@/components/InsufficientCreditsModal";

const JobFeedPage = lazy(() => import("@/pages/JobFeedPage").then(m => ({ default: m.JobFeedPage })));
const ResumeProfilePage = lazy(() => import("@/pages/ResumeProfilePage").then(m => ({ default: m.ResumeProfilePage })));
const InterviewHubPage = lazy(() => import("@/pages/InterviewHubPage").then(m => ({ default: m.InterviewHubPage })));
const FavoritesPage = lazy(() => import("@/pages/FavoritesPage").then(m => ({ default: m.FavoritesPage })));
const AdminDashboardPage = lazy(() => import("@/pages/AdminDashboardPage").then(m => ({ default: m.AdminDashboardPage })));
const AdminReviewPage = lazy(() => import("@/pages/AdminReviewPage").then(m => ({ default: m.AdminReviewPage })));
const MatchEvidenceDrawer = lazy(() => import("@/components/MatchEvidenceDrawer").then(m => ({ default: m.MatchEvidenceDrawer })));
const CompanyDetailDrawer = lazy(() => import("@/components/CompanyDetailDrawer").then(m => ({ default: m.CompanyDetailDrawer })));
const CopilotDrawer = lazy(() => import("@/components/CopilotDrawer").then(m => ({ default: m.CopilotDrawer })));

type AuthStatus = "loading" | "authenticated" | "unauthenticated" | "unavailable";

function ReloadNotice() {
  return (
    <div role="alert" className="min-h-[100dvh] flex flex-col items-center justify-center gap-4 bg-canvas p-6 text-sm text-slate-700">
      暂时无法加载页面，请检查网络后重试。
      <button className="rounded-full bg-ink-900 px-5 py-2.5 font-semibold text-white" onClick={() => window.location.reload()}>重新加载</button>
    </div>
  );
}

class PageBoundary extends Component<{ children: React.ReactNode }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    return this.state.failed ? <ReloadNotice /> : this.props.children;
  }
}

function JobPilotShell() {
  const navigate = useNavigate();
  const location = useLocation();
  usePageViewTracker();

  const [authStatus, setAuthStatus] = useState<AuthStatus>("loading");
  const [authUser, setAuthUser] = useState<AuthMeResponse | null>(null);
  const [accountSessionKey, setAccountSessionKey] = useState<number>(0);

  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [resumes, setResumes] = useState<ResumeSummary[]>([]);
  const [activeResumeId, setActiveResumeId] = useState<string | null>(null);
  const [totalJobsBadge, setTotalJobsBadge] = useState<number>(0);
  const [favoritesCount, setFavoritesCount] = useState<number>(0);
  const [adminPendingCount, setAdminPendingCount] = useState<number>(0);
  const [creditsPulseKey, setCreditsPulseKey] = useState<number>(0);
  const [interviewRefreshToken, setInterviewRefreshToken] = useState<number>(0);
  const [matchingVersion, setMatchingVersion] = useState<number>(0);
  const lastFeedMatchingVersionRef = useRef<number>(0);
  const [feedFilterCommand, setFeedFilterCommand] = useState<{
    patch: SearchContextPatch;
    seq: number;
  } | null>(null);
  const copilotTriggerSeqRef = useRef<number>(1);

  // Drawers & Modals state
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [evidenceJobId, setEvidenceJobId] = useState<string | null>(null);
  const [evidenceResumeId, setEvidenceResumeId] = useState<string | null>(null);
  const [evidenceScrollToApply, setEvidenceScrollToApply] = useState(false);

  const [companyOpen, setCompanyOpen] = useState(false);
  const [companyTarget, setCompanyTarget] = useState<string | null>(null);

  const [copilotOpen, setCopilotOpen] = useState(false);
  const [copilotContext, setCopilotContext] = useState<CopilotContext>({});

  const [submitQOpen, setSubmitQOpen] = useState(false);
  const [submitQCompany, setSubmitQCompany] = useState<string>("");

  const [guideOpen, setGuideOpen] = useState(false);
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [creditsInfoOpen, setCreditsInfoOpen] = useState(false);
  const [insufficientCreditsOpen, setInsufficientCreditsOpen] = useState(false);
  const [creditsPolicy, setCreditsPolicy] = useState<CreditsPolicyResponse | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .getCreditsPolicy()
      .then((res) => {
        if (!cancelled) setCreditsPolicy(res);
      })
      .catch(() => {
        // Non-blocking fallback defaults inside CreditsInfoDialog
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const resetAllAccountState = useCallback((clearCacheUserId?: string | null) => {
    clearAuthToken();
    if (clearCacheUserId) {
      clearDeliveryContact(clearCacheUserId);
    }
    setAuthUser(null);
    setProfile(null);
    setResumes([]);
    setActiveResumeId(null);
    setTotalJobsBadge(0);
    setFavoritesCount(0);
    setAdminPendingCount(0);
    setFeedFilterCommand(null);
    setEvidenceOpen(false);
    setEvidenceJobId(null);
    setEvidenceResumeId(null);
    setCompanyOpen(false);
    setCompanyTarget(null);
    setCopilotOpen(false);
    setCopilotContext({});
    setSubmitQOpen(false);
    setGuideOpen(false);
    setFeedbackOpen(false);
    setMatchingVersion(0);
    lastFeedMatchingVersionRef.current = 0;
    setAccountSessionKey((k) => k + 1);
  }, []);

  const bumpMatchingVersion = useCallback((showFeedToast = true) => {
    setMatchingVersion((v) => {
      const next = v + 1;
      if (!showFeedToast) {
        lastFeedMatchingVersionRef.current = next;
      }
      return next;
    });
  }, []);

  const applyResumes = useCallback((items: ResumeSummary[]) => {
    setResumes(items);
    setActiveResumeId((items.find((r) => r.is_active) ?? items[0])?.id ?? null);
  }, []);

  const refreshResumes = useCallback(async () => {
    try {
      const res = await api.listResumes();
      applyResumes(res.items);
    } catch {
      // Keep the last known versions while offline.
    }
  }, [applyResumes]);

  // Register global 401 handler
  useEffect(() => {
    setUnauthorizedHandler(() => {
      resetAllAccountState(null);
      setAuthStatus("unauthenticated");
      navigate("/login", { replace: true });
    });
    return () => setUnauthorizedHandler(null);
  }, [navigate, resetAllAccountState]);

  // Bootstrap session from Access Token or silently restore via HttpOnly Refresh Cookie
  useEffect(() => {
    let cancelled = false;
    async function bootstrap() {
      const hadToken = Boolean(loadAuthToken());
      try {
        if (!hadToken) {
          const refreshed = await api.refresh();
          if (cancelled) return;
          if (!refreshed) {
            setAuthStatus("unauthenticated");
            return;
          }
        }
        const [me, prof, list] = await Promise.all([api.authMe(), api.getProfile(), api.listResumes()]);
        if (cancelled) return;
        setAuthUser(me);
        setProfile(prof);
        applyResumes(list.items);
        setAuthStatus("authenticated");
      } catch {
        if (cancelled) return;
        setAuthStatus(loadAuthToken() ? "unavailable" : "unauthenticated");
      }
    }
    void bootstrap();
    return () => {
      cancelled = true;
    };
  }, [applyResumes]);

  const handleAuthenticated = useCallback(
    async (res: AuthTokenResponse) => {
      saveAuthToken(res.access_token);
      setAccountSessionKey((k) => k + 1);
      setCopilotOpen(false);
      setCopilotContext({});
      setEvidenceOpen(false);
      setCompanyOpen(false);
      setResumes([]);
      setActiveResumeId(null);
      setFavoritesCount(0);
      setAuthUser(res.user);

      try {
        const prof = await api.getProfile();
        setProfile(prof);
      } catch {
        // Fallback minimal profile if transient error
      }
      await refreshResumes();
      setAuthStatus("authenticated");
      navigate(res.user.onboarding_completed ? "/" : "/onboarding", {
        replace: true,
      });
    },
    [navigate, refreshResumes],
  );

  const handleLogout = useCallback(() => {
    const prevId = profile?.id ?? authUser?.id ?? null;
    void api.logout().catch(() => {
      // Non-blocking best-effort server revocation
    });
    resetAllAccountState(prevId);
    setAuthStatus("unauthenticated");
    navigate("/login", { replace: true });
  }, [authUser?.id, navigate, profile?.id, resetAllAccountState]);

  const handleProfileUpdated = useCallback((next: UserProfile) => {
    setProfile(next);
    setAuthUser((prev) =>
      prev
        ? {
            ...prev,
            onboarding_completed: next.onboarding_completed,
            role: next.role ?? prev.role,
            is_unlimited: next.is_unlimited ?? prev.is_unlimited,
            credits: next.credits,
            free_daily_advanced_remaining: next.free_daily_advanced_remaining,
            daily_llm_calls: next.daily_llm_calls,
            daily_quota_limit: next.daily_quota_limit,
          }
        : prev,
    );
  }, []);

  const activeResumeLabel = (() => {
    const found = resumes.find((r) => r.id === activeResumeId);
    return found ? found.version_label || found.file_name : undefined;
  })();

  const handleSelectResume = useCallback(
    async (resumeId: string) => {
      await api.activateResume(resumeId);
      setActiveResumeId(resumeId);
      await refreshResumes();
      bumpMatchingVersion(false);
    },
    [refreshResumes, bumpMatchingVersion],
  );

  const handleResumeUploaded = useCallback((uploaded: ResumeDetail) => {
    const extractedRaw = (
      uploaded.parsed_profile as { extracted_skills?: unknown } | null
    )?.extracted_skills;
    const skillsCount = Array.isArray(extractedRaw) ? extractedRaw.length : 0;

    const summary: ResumeSummary = {
      id: uploaded.id,
      file_name: uploaded.file_name,
      version_label: uploaded.version_label,
      is_active: true,
      skills_count: skillsCount,
      created_at: uploaded.created_at,
    };
    setResumes((prev) => [
      summary,
      ...prev
        .filter((r) => r.id !== uploaded.id)
        .map((r) => ({ ...r, is_active: false })),
    ]);
    setActiveResumeId(uploaded.id);
    bumpMatchingVersion(true);
  }, [bumpMatchingVersion]);

  const handleOpenEvidence = useCallback(
    (jobId: string, resumeId: string | null, scrollToApply = false) => {
      setCompanyOpen(false);
      setEvidenceJobId(jobId);
      setEvidenceResumeId(resumeId);
      setEvidenceScrollToApply(scrollToApply);
      setEvidenceOpen(true);
    },
    [],
  );

  const handleOpenCompany = useCallback((companyName: string) => {
    setEvidenceOpen(false);
    setCompanyTarget(companyName);
    setCompanyOpen(true);
  }, []);

  const handleAskCopilot = useCallback(
    (ctx: {
      actionType?: CopilotActionType;
      companyName?: string;
      jobId?: string;
      jobTitle?: string;
      resumeId?: string | null;
      questionId?: string;
      questionText?: string;
      searchPatch?: SearchContextPatch;
      prompt?: string;
      autoSend?: boolean;
    }) => {
      const nextSeq = copilotTriggerSeqRef.current + 1;
      copilotTriggerSeqRef.current = nextSeq;
      setCopilotContext({
        actionType: ctx.actionType,
        companyName: ctx.companyName,
        jobId: ctx.jobId,
        jobTitle: ctx.jobTitle,
        resumeId: ctx.resumeId ?? activeResumeId,
        questionId: ctx.questionId,
        questionText: ctx.questionText,
        searchPatch: ctx.searchPatch,
        initialPrompt: ctx.prompt,
        autoSend: ctx.autoSend,
        triggerKey: nextSeq,
      });
      setCopilotOpen(true);
    },
    [activeResumeId],
  );

  const handleQuotaUpdated = useCallback((quota: QuotaEventPayload) => {
    setProfile((prev) => {
      if (!prev) return prev;
      if (prev.credits !== quota.credits) {
        setCreditsPulseKey((k) => k + 1);
      }
      return {
        ...prev,
        credits: quota.credits,
        is_unlimited: quota.is_unlimited ?? prev.is_unlimited,
        free_daily_advanced_remaining: quota.free_daily_advanced_remaining,
        daily_llm_calls: quota.daily_llm_calls,
        daily_quota_limit: quota.daily_quota_limit,
        free_daily_basic_remaining:
          quota.free_daily_basic_remaining ??
          Math.max(0, quota.daily_quota_limit - quota.daily_llm_calls),
        free_daily_basic_limit:
          quota.free_daily_basic_limit ?? quota.daily_quota_limit,
      };
    });
    setAuthUser((prev) =>
      prev
        ? {
            ...prev,
            credits: quota.credits,
            free_daily_advanced_remaining: quota.free_daily_advanced_remaining,
            daily_llm_calls: quota.daily_llm_calls,
            daily_quota_limit: quota.daily_quota_limit,
            free_daily_basic_remaining:
              quota.free_daily_basic_remaining ??
              Math.max(0, quota.daily_quota_limit - quota.daily_llm_calls),
            free_daily_basic_limit:
              quota.free_daily_basic_limit ?? quota.daily_quota_limit,
          }
        : prev,
    );
  }, []);

  const handleApplySearchFilterPatch = useCallback(
    (patch: SearchContextPatch) => {
      setFeedFilterCommand((prev) => ({ patch, seq: (prev?.seq ?? 0) + 1 }));
      if (location.pathname !== "/" && location.pathname !== "/jobs") {
        navigate("/");
      }
    },
    [location.pathname, navigate],
  );

  const handleOpenShareQuestion = useCallback((companyName?: string) => {
    setSubmitQCompany(companyName ?? "");
    setSubmitQOpen(true);
  }, []);

  const handleQuestionSubmitted = useCallback(
    (payload: {
      companyName: string;
      currentCredits: number;
      creditsAwarded: number;
      remainingDailyRewards: number;
    }) => {
      setProfile((prev) =>
        prev ? { ...prev, credits: payload.currentCredits } : prev,
      );
      if (payload.creditsAwarded > 0) {
        setCreditsPulseKey((k) => k + 1);
      }
      api
        .getProfile()
        .then((p) => handleProfileUpdated(p))
        .catch(() => {
          // Non-blocking
        });
      setInterviewRefreshToken((t) => t + 1);
    },
    [handleProfileUpdated],
  );

  const handleGoToInterviews = useCallback(
    (companyName: string) => {
      navigate(`/interviews?company=${encodeURIComponent(companyName)}`);
    },
    [navigate],
  );

  const isAuthenticated = authStatus === "authenticated";
  const isAdmin =
    profile?.role === "admin" ||
    authUser?.role === "admin" ||
    Boolean(profile?.is_unlimited || authUser?.is_unlimited);
  const onboardingCompleted = Boolean(
    profile?.onboarding_completed ?? authUser?.onboarding_completed ?? false,
  );

  useEffect(() => {
    if (!isAuthenticated || !isAdmin) {
      setAdminPendingCount(0);
      return;
    }
    let cancelled = false;
    api
      .getAdminPendingSummary()
      .then((res) => {
        if (!cancelled) setAdminPendingCount(res.total_pending);
      })
      .catch(() => {
        // Non-blocking
      });
    return () => {
      cancelled = true;
    };
  }, [isAuthenticated, isAdmin]);

  if (authStatus === "unavailable") return <ReloadNotice />;

  if (authStatus === "loading") {
    return (
      <div className="min-h-[100dvh] bg-[#F3F8F6] flex items-center justify-center">
        <div className="flex items-center gap-2.5 text-xs text-slate-500">
          <span className="w-2.5 h-2.5 rounded-full bg-[#00E599] animate-pulse" />
          <span>正在加载你的求职工作台…</span>
        </div>
      </div>
    );
  }

  const requireWorkbench = (node: React.ReactNode) => {
    if (!isAuthenticated) {
      return <Navigate to="/login" replace />;
    }
    if (!onboardingCompleted) {
      return <Navigate to="/onboarding" replace />;
    }
    return (
      <AppLayout
        profile={profile}
        authUser={authUser}
        totalJobsBadge={totalJobsBadge}
        favoritesCount={favoritesCount}
        adminPendingCount={adminPendingCount}
        creditsPulseKey={creditsPulseKey}
        resumes={resumes}
        activeResumeId={activeResumeId}
        onSelectResume={handleSelectResume}
        onAskCopilot={handleAskCopilot}
        onOpenGuide={() => setGuideOpen(true)}
        onOpenFeedback={() => setFeedbackOpen(true)}
        onOpenCreditsInfo={() => setCreditsInfoOpen(true)}
        onLogout={handleLogout}
      >
        <Suspense fallback={
          <div role="status" aria-label="正在加载页面" className="space-y-4 p-4 md:p-6">
            <Skeleton className="h-7 w-40 rounded-lg" />
            <Skeleton className="h-28 rounded-2xl" />
            <Skeleton className="h-28 rounded-2xl" />
          </div>
        }>
          {node}
        </Suspense>
      </AppLayout>
    );
  };

  return (
    <>
      <Routes>
        <Route
          path="/login"
          element={
            isAuthenticated ? (
              <Navigate to={onboardingCompleted ? "/" : "/onboarding"} replace />
            ) : (
              <AuthPage
                initialMode="login"
                onAuthenticated={(res) => void handleAuthenticated(res)}
              />
            )
          }
        />
        <Route
          path="/register"
          element={
            isAuthenticated ? (
              <Navigate to={onboardingCompleted ? "/" : "/onboarding"} replace />
            ) : (
              <AuthPage
                initialMode="register"
                onAuthenticated={(res) => void handleAuthenticated(res)}
              />
            )
          }
        />
        <Route
          path="/onboarding"
          element={
            !isAuthenticated ? (
              <Navigate to="/login" replace />
            ) : (
              <OnboardingFlow
                key={`onboarding-${accountSessionKey}`}
                profile={profile}
                onProfileUpdated={handleProfileUpdated}
                onResumeUploaded={handleResumeUploaded}
              />
            )
          }
        />
        <Route
          path="/"
          element={requireWorkbench(
            <JobFeedPage
              key={`feed-rec-${accountSessionKey}`}
              mode="recommended"
              profile={profile}
              resumes={resumes}
              activeResumeId={activeResumeId}
              onSelectResume={handleSelectResume}
              onOpenEvidence={handleOpenEvidence}
              onOpenCompany={handleOpenCompany}
              onAskCopilot={handleAskCopilot}
              onWaterlineLoaded={setTotalJobsBadge}
              onFavoritesChanged={setFavoritesCount}
              onOpenCreditsInfo={() => setCreditsInfoOpen(true)}
              externalFilterCommand={feedFilterCommand}
              matchingVersion={matchingVersion}
              lastLoadedMatchingVersionRef={lastFeedMatchingVersionRef}
            />,
          )}
        />
        <Route
          path="/jobs"
          element={requireWorkbench(
            <JobFeedPage
              key={`feed-pub-${accountSessionKey}`}
              mode="public"
              profile={profile}
              resumes={resumes}
              activeResumeId={activeResumeId}
              onSelectResume={handleSelectResume}
              onOpenEvidence={handleOpenEvidence}
              onOpenCompany={handleOpenCompany}
              onAskCopilot={handleAskCopilot}
              onWaterlineLoaded={setTotalJobsBadge}
              onFavoritesChanged={setFavoritesCount}
              onOpenCreditsInfo={() => setCreditsInfoOpen(true)}
              externalFilterCommand={feedFilterCommand}
              matchingVersion={matchingVersion}
            />,
          )}
        />
        <Route
          path="/favorites"
          element={requireWorkbench(
            <FavoritesPage
              key={`fav-${accountSessionKey}`}
              onOpenEvidence={(jobId) =>
                handleOpenEvidence(jobId, activeResumeId, false)
              }
              onOpenCompany={handleOpenCompany}
              onCountLoaded={setFavoritesCount}
            />,
          )}
        />
        <Route
          path="/resume"
          element={requireWorkbench(
            <ResumeProfilePage
              key={`resume-${accountSessionKey}`}
              profile={profile}
              resumes={resumes}
              activeResumeId={activeResumeId}
              onRefreshResumes={refreshResumes}
              onSelectResume={handleSelectResume}
              onProfileUpdated={handleProfileUpdated}
              onMatchingDataChanged={() => bumpMatchingVersion(true)}
              onAskCopilot={handleAskCopilot}
            />,
          )}
        />
        <Route
          path="/interviews"
          element={requireWorkbench(
            <InterviewHubPage
              key={`interviews-${accountSessionKey}`}
              refreshToken={interviewRefreshToken}
              profile={profile}
              activeResumeId={activeResumeId}
              activeResumeLabel={activeResumeLabel}
              onShareQuestion={handleOpenShareQuestion}
              onAskCopilot={handleAskCopilot}
            />,
          )}
        />
        <Route
          path="/admin"
          element={<Navigate to={isAdmin ? "/admin/dashboard" : "/"} replace />}
        />
        <Route
          path="/admin/dashboard"
          element={
            !isAuthenticated ? (
              <Navigate to="/login" replace />
            ) : !isAdmin ? (
              <Navigate to="/" replace />
            ) : (
              requireWorkbench(
                <AdminDashboardPage key={`admin-dashboard-${accountSessionKey}`} />,
              )
            )
          }
        />
        <Route
          path="/admin/reviews"
          element={
            !isAuthenticated ? (
              <Navigate to="/login" replace />
            ) : !isAdmin ? (
              <Navigate to="/" replace />
            ) : (
              requireWorkbench(
                <AdminReviewPage
                  key={`admin-reviews-${accountSessionKey}`}
                  onPendingSummaryChanged={({ totalPending }) =>
                    setAdminPendingCount(totalPending)
                  }
                />,
              )
            )
          }
        />
        <Route
          path="*"
          element={
            <Navigate
              to={
                !isAuthenticated
                  ? "/login"
                  : onboardingCompleted
                    ? "/"
                    : "/onboarding"
              }
              replace
            />
          }
        />
      </Routes>

      {/* Floating Glass Drawers & Centered Modals */}
      {isAuthenticated && (
        <>
          <Suspense fallback={<div role="status" className="fixed top-4 left-1/2 -translate-x-1/2 z-[100] rounded-full bg-ink-900 px-4 py-2 text-xs text-white shadow-lg">正在加载…</div>}>
          {evidenceJobId && <MatchEvidenceDrawer
            open={evidenceOpen}
            jobId={evidenceJobId}
            resumeId={evidenceResumeId}
            matchingVersion={matchingVersion}
            profile={profile}
            scrollToApply={evidenceScrollToApply}
            onClose={() => setEvidenceOpen(false)}
            onOpenCompany={handleOpenCompany}
            onAskCopilot={handleAskCopilot}
          />}

          {companyTarget && <CompanyDetailDrawer
            open={companyOpen}
            companyName={companyTarget}
            onClose={() => setCompanyOpen(false)}
            onOpenJob={(jobId) => handleOpenEvidence(jobId, activeResumeId, false)}
            onGoToInterviews={handleGoToInterviews}
            onShareQuestion={handleOpenShareQuestion}
          />}

          {copilotContext.triggerKey && <CopilotDrawer
            key={`copilot-${accountSessionKey}`}
            open={copilotOpen}
            context={copilotContext}
            activeResumeId={activeResumeId}
            activeResumeLabel={activeResumeLabel}
            profile={profile}
            onClose={() => setCopilotOpen(false)}
            onQuotaUpdated={handleQuotaUpdated}
            onApplySearchFilterPatch={handleApplySearchFilterPatch}
            onOpenJobEvidence={(jobId) => handleOpenEvidence(jobId, activeResumeId, false)}
            onOpenShareQuestion={handleOpenShareQuestion}
            onOpenFeedback={() => setFeedbackOpen(true)}
            onOpenCreditsInfo={() => setCreditsInfoOpen(true)}
            onInsufficientCredits={() => setInsufficientCreditsOpen(true)}
          />}
          </Suspense>

          <SubmitQuestionModal
            open={submitQOpen}
            defaultCompanyName={submitQCompany}
            onClose={() => setSubmitQOpen(false)}
            onSubmitted={handleQuestionSubmitted}
          />

          <FeedbackModal
            open={feedbackOpen}
            pageContext={location.pathname}
            onClose={() => setFeedbackOpen(false)}
          />

          <NewUserGuideModal
            open={guideOpen}
            onClose={() => setGuideOpen(false)}
            onReplayOnboarding={() => {
              setGuideOpen(false);
              navigate("/onboarding");
            }}
          />

          <CreditsInfoDialog
            open={creditsInfoOpen}
            credits={profile?.credits ?? authUser?.credits ?? 10}
            isUnlimited={isAdmin}
            policy={creditsPolicy}
            onOpenChange={setCreditsInfoOpen}
            onOpenFeedback={() => setFeedbackOpen(true)}
          />

          <InsufficientCreditsModal
            open={insufficientCreditsOpen}
            onOpenChange={setInsufficientCreditsOpen}
            onOpenFeedback={() => setFeedbackOpen(true)}
          />
        </>
      )}
    </>
  );
}

export default function App() {
  return (
    <MotionConfig reducedMotion="user">
      <BrowserRouter>
        <ToastProvider>
          <PageBoundary>
            <JobPilotShell />
          </PageBoundary>
        </ToastProvider>
      </BrowserRouter>
    </MotionConfig>
  );
}
