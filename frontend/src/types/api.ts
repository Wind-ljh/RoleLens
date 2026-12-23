/**
 * 职镜 RoleLens 冻结前端 API 类型契约（Phase 4C.5）
 * 严格对齐后端 FastAPI Pydantic v2 Schema，作为前端组件与 Figma MCP 还原的唯一类型基准。
 */

/** 系统健康状态（GET /health） */
export interface HealthStatus {
  status: string;
  database: string;
  pgvector_enabled: boolean;
}

/** 岗位关联的原始采集源（M:N 关联详情） */
export interface LinkedSourceItem {
  source_id: string;
  source_platform: string;
  source_channel: string;
  external_job_id: string;
  url: string;
  raw_title: string;
  content_hash: string;
  published_at: string | null;
  fetched_at: string;
  is_primary: boolean;
}

/** 岗位分页列表条目（GET /api/jobs） */
export interface JobListItem {
  id: string;
  title: string;
  company_name: string | null;
  city: string | null;
  category: string | null;
  source_type: string;
  extraction_status: string;
  salary_raw: string | null;
  published_at: string | null;
  days_since_published: number | null;
  is_potentially_stale: boolean;
  created_at: string;
  source_platforms: string[];
  primary_source_url: string | null;
}

/** 岗位分页列表响应（GET /api/jobs） */
export interface JobListResponse {
  total: number;
  page: number;
  page_size: number;
  items: JobListItem[];
}

/** 不可变岗位原文分块 */
export interface JobDescriptionChunk {
  chunk_id: string;
  text: string;
}

/** 确定性提取的正文投递方式与原帖外链 */
export interface ApplyChannels {
  apply_urls: string[];
  apply_emails: string[];
  source_urls: string[];
}

/** 单岗位详情响应（GET /api/jobs/{job_id}） */
export interface JobDetail extends JobListItem {
  employment_type: string | null;
  degree_requirement: string | null;
  recruitment_batch: string | null;
  graduation_cohort: string | null;
  salary_min: number | null;
  salary_max: number | null;
  description_clean: string;
  description_chunks: JobDescriptionChunk[] | null;
  updated_at: string;
  sources: LinkedSourceItem[];
  apply_channels: ApplyChannels;
}

/** 脱敏后的简历分区切片 */
export interface ResumeChunk {
  chunk_id: string;
  section: string;
  text: string;
}

/** 简历列表概要条目（GET /api/resumes） */
export interface ResumeSummary {
  id: string;
  file_name: string;
  version_label: string | null;
  is_active: boolean;
  skills_count: number;
  created_at: string;
}

/** 简历列表响应（GET /api/resumes） */
export interface ResumeListResponse {
  total: number;
  items: ResumeSummary[];
}

/** 简历详情响应（POST /api/resumes/upload, GET/PATCH /api/resumes/{resume_id}, POST /api/resumes/{resume_id}/activate） */
export interface ResumeDetail {
  id: string;
  file_name: string;
  file_type: string;
  file_hash: string;
  major: string | null;
  graduation_cohort: string | null;
  version_label: string | null;
  is_active: boolean;
  resume_chunks: ResumeChunk[];
  parsed_profile: Record<string, unknown> | null;
  vectorized: boolean;
  created_at: string;
}

/** 简历人工校对部分更新请求（PATCH /api/resumes/{resume_id}） */
export interface ResumePatchRequest {
  major?: string | null;
  graduation_cohort?: string | null;
  version_label?: string | null;
  resume_chunks?: ResumeChunk[];
  parsed_profile?: Record<string, unknown> | null;
}

/** 手机端/粘贴文本创建简历请求（POST /api/resumes/upload-text） */
export interface ResumeTextUploadRequest {
  text: string;
  version_label?: string | null;
  major?: string | null;
  graduation_cohort?: string | null;
}

/** 简历原子删除响应（DELETE /api/resumes/{resume_id}） */
export interface ResumeDeleteResponse {
  resume_id: string;
  db_deleted: boolean;
  file_deleted: boolean;
  new_active_resume_id?: string | null;
}

/** 用户求职画像与商业化配额状态（GET/PATCH /api/profile） */
export interface UserProfile {
  id: string;
  username: string;
  email: string | null;
  education_level: string | null;
  graduation_cohort: string | null;
  onboarding_completed: boolean;
  role?: "user" | "admin";
  is_unlimited?: boolean;
  target_cities: string[];
  target_categories: string[];
  target_job_types: string[];
  available_months: number | null;
  expected_salary_min: number | null;
  plan_tier: string;
  credits: number;
  daily_llm_calls: number;
  daily_quota_limit: number;
  free_daily_advanced_remaining: number;
  free_daily_basic_remaining?: number;
  free_daily_basic_limit?: number;
  daily_quota_reset_date: string | null;
  contact_name: string | null;
  contact_email: string | null;
  contact_phone: string | null;
  created_at: string;
  updated_at: string;
}

/** 用户求职偏好更新请求（PATCH /api/profile） */
export interface UserProfilePatchRequest {
  education_level?: string | null;
  graduation_cohort?: string | null;
  onboarding_completed?: boolean;
  target_cities?: string[];
  target_categories?: string[];
  target_job_types?: string[];
  available_months?: number | null;
  expected_salary_min?: number | null;
  contact_name?: string | null;
  contact_email?: string | null;
  contact_phone?: string | null;
}

/** 个性化推荐请求（POST /api/recommendations） */
export interface RecommendationRequest {
  resume_id: string;
  top_k?: number;
  offset?: number;
  city?: string | null;
  category?: string | null;
  source_platform?: string | null;
  keyword?: string | null;
  published_within_days?: number | null;
}

/** 冻结基线推荐分明细（S_base = 0.45*S_sem + 0.35*S_skill + 0.20*S_pref） */
export interface ScoreBreakdown {
  match_score: number;
  s_semantic: number;
  s_skill: number;
  s_preference: number;
}

/** 硬性资格三态门控状态 */
export type GateStatus = "pass" | "fail" | "unknown";

/** 单项硬性资格核验明细 */
export interface GateCheckItem {
  dimension: "education" | "graduation_cohort" | "min_internship_months";
  status: GateStatus;
  job_requirement: string | null;
  user_value: string | null;
  verification_status: string | null;
  reason: string;
}

/** 单条推荐岗位条目 */
export interface RecommendationItem {
  job_id: string;
  title: string;
  company_name: string | null;
  city: string | null;
  category: string | null;
  salary_raw: string | null;
  source_platforms: string[];
  published_at: string | null;
  days_since_published: number | null;
  is_potentially_stale: boolean;
  match_score: number;
  score_breakdown: ScoreBreakdown;
  gate_status: GateStatus;
  gate_checks: GateCheckItem[];
  unknown_reasons: string[];
  matched_skills: string[];
  missing_required_skills: string[];
  missing_preferred_skills: string[];
}

/** 推荐漏斗各阶段耗时（毫秒） */
export interface RecommendationTiming {
  sql_filter_ms: number;
  recall_rrf_ms: number;
  rerank_ms: number;
  scoring_gate_ms: number;
  total_ms: number;
}

/** 个性化推荐响应（POST /api/recommendations） */
export interface RecommendationResponse {
  session_id: string;
  primary_items: RecommendationItem[];
  gated_out_items: RecommendationItem[];
  total_matched?: number;
  total_primary?: number;
  has_more?: boolean;
  reranker_used: boolean;
  reranker_fallback: boolean;
  fallback_notice: string | null;
  cache_hit?: boolean;
  timing_ms: RecommendationTiming;
}

/** JD 原文证据左闭右开高亮区间 [start_offset, end_offset) */
export interface EvidenceHighlightSpan {
  chunk_id: string;
  start_offset: number;
  end_offset: number;
  label: string;
  category: "skill" | "hard_requirement";
  verification_status: string;
  verification_tier: number | null;
}

/** 带高亮标注的 JD 分块 */
export interface AnnotatedJdChunk {
  chunk_id: string;
  text: string;
  highlights: EvidenceHighlightSpan[];
}

/** 命中的脱敏简历分区切片 */
export interface MatchedResumeChunk {
  chunk_id: string;
  section: string;
  text: string;
  matched_terms: string[];
}

/** 双端匹配证据详情（GET /api/recommendations/{job_id}/evidence） */
export interface MatchEvidenceDetail {
  job_id: string;
  resume_id: string;
  title: string;
  company_name: string | null;
  score_breakdown: ScoreBreakdown;
  gate_status: GateStatus;
  gate_checks: GateCheckItem[];
  matched_skills: string[];
  missing_required_skills: string[];
  missing_preferred_skills: string[];
  jd_chunks: AnnotatedJdChunk[];
  resume_chunks: MatchedResumeChunk[];
  apply_channels: ApplyChannels;
}

/** 用户显式反馈/收藏动作枚举 */
export type FeedbackAction = "interested" | "not_matched" | "saved" | "applied";

/** 提交反馈/收藏请求（POST /api/feedback） */
export interface FeedbackRequest {
  job_id: string;
  action: FeedbackAction;
  reason_tags?: string[];
}

/** 反馈写入响应（POST /api/feedback） */
export interface FeedbackResponse {
  id: string;
  user_id: string;
  job_id: string;
  action: FeedbackAction;
  reason_tags: string[];
  saved_version_id: string | null;
  created_at: string;
}

/** 收藏列表条目（含读时版本比对标记，GET /api/favorites） */
export interface FavoriteJobItem {
  feedback_id: string;
  job_id: string;
  title: string;
  company_name: string | null;
  city: string | null;
  salary_raw: string | null;
  saved_version_id: string | null;
  latest_version_id: string | null;
  version_changed: boolean;
  saved_at: string;
}

/** 收藏列表响应（GET /api/favorites） */
export interface FavoritesResponse {
  total: number;
  items: FavoriteJobItem[];
}

/** 单数据源同步水位线条目 */
export interface SourceWaterlineItem {
  source_name: string;
  display_name?: string;
  channel: string;
  endpoint_url: string;
  last_success_at: string | null;
  last_run_at: string | null;
  last_published_at: string | null;
  last_status: string | null;
  active_job_count: number;
}

/** 全专业岗位分类计数条目 */
export interface CategoryWaterlineItem {
  code: string;
  label: string;
  active_job_count: number;
}

/** 数据源同步水位线响应（GET /api/meta/waterline） */
export interface SourceWaterlineResponse {
  total_active_jobs: number;
  sources: SourceWaterlineItem[];
  categories?: CategoryWaterlineItem[];
  generated_at: string;
}

/** 从 JD 分块中提取的公司简介原文片段 */
export interface CompanyIntroSnippet {
  source_job_id: string;
  chunk_id: string;
  text: string;
}

/** 公司详情页在招岗位简要条目 */
export interface CompanyActiveJobItem {
  id: string;
  title: string;
  city: string | null;
  salary_raw: string | null;
  source_type: string;
  published_at: string | null;
  days_since_published: number | null;
  is_potentially_stale: boolean;
}

/** 社区与工商口碑检索直达链接 */
export interface CommunitySearchLink {
  platform: string;
  label: string;
  url: string;
}

/** 面试轮次与题型枚举 */
export type InterviewRound = "first" | "second" | "third" | "hr" | "written_test";
export type InterviewQuestionType =
  | "algorithm"
  | "fundamentals"
  | "project"
  | "system_design"
  | "behavioral";

/** 公司真实面试题条目 */
export interface InterviewQuestionItem {
  id: string;
  company_name: string;
  job_title: string;
  interview_round: InterviewRound;
  question_type: InterviewQuestionType;
  question_text: string;
  answer_hint: string | null;
  credits_awarded: number;
  status: string;
  created_at: string;
}

/** 提交公司面试题请求（POST /api/companies/questions） */
export interface InterviewQuestionCreateRequest {
  company_name: string;
  job_title: string;
  interview_round: InterviewRound;
  question_type: InterviewQuestionType;
  question_text: string;
  answer_hint?: string | null;
}

/** 提交公司面试题响应（POST /api/companies/questions） */
export interface InterviewQuestionCreateResponse {
  question: InterviewQuestionItem;
  credits_awarded: number;
  remaining_daily_rewards: number;
  current_credits: number;
  message?: string;
}

/** 合规公司信息聚合响应（GET /api/companies/detail） */
export interface CompanyDetailResponse {
  company_name: string;
  active_job_count: number;
  cities: string[];
  categories: string[];
  source_platforms: string[];
  intro_snippets: CompanyIntroSnippet[];
  active_jobs: CompanyActiveJobItem[];
  community_search_links: CommunitySearchLink[];
  disclaimer: string;
  interview_question_count: number;
  interview_questions: InterviewQuestionItem[];
}

export interface LatestAlumniShareItem {
  id: string;
  company_name: string;
  job_title: string;
  question_type: InterviewQuestionType;
  interview_round: InterviewRound;
  question_text_snippet: string;
  created_at: string;
  relative_time: string;
}

export interface CompanyOverviewItem {
  company_name: string;
  normalized_company_name: string;
  question_count: number;
  recent_30d_count: number;
  latest_updated_at: string;
  category?: string | null;
  active_job_count?: number;
  desc?: string | null;
}

export interface InterviewHubOverviewResponse {
  company_count: number;
  question_count: number;
  recent_30d_count: number;
  latest_shares: LatestAlumniShareItem[];
  companies: CompanyOverviewItem[];
}

export interface InterviewSearchResultItem {
  id: string;
  company_name: string;
  job_title: string;
  interview_round: InterviewRound;
  question_type: InterviewQuestionType;
  question_text: string;
  created_at: string;
}

export interface InterviewSearchResponse {
  total: number;
  companies: CompanyOverviewItem[];
  questions: InterviewSearchResultItem[];
}

/** 产品级反馈分类与处理状态枚举 */
export type ProductFeedbackSubmitCategory =
  | "bug_report"
  | "feature_request"
  | "other";
export type ProductFeedbackCategory =
  | ProductFeedbackSubmitCategory
  | "ux_feedback"
  | "billing_credits"
  | (string & {});
export type ProductFeedbackStatus =
  | "pending"
  | "approved"
  | "rejected"
  | "adopted"
  | "resolved"
  | "dismissed";

/** 提交产品反馈请求（POST /api/support-feedback） */
export interface ProductFeedbackCreateRequest {
  category: ProductFeedbackSubmitCategory;
  details: string;
  want_email_followup?: boolean;
  contact_email?: string | null;
  page_context?: string | null;
}

/** 产品反馈记录条目（GET /api/support-feedback/mine） */
export interface ProductFeedbackItem {
  id: string;
  user_id: string;
  category: ProductFeedbackCategory;
  details: string;
  want_email_followup: boolean;
  contact_email: string | null;
  page_context: string | null;
  status: ProductFeedbackStatus;
  credits_awarded: number;
  admin_note: string | null;
  admin_reply?: string | null;
  reviewed_by?: string | null;
  reviewed_at: string | null;
  created_at: string;
}

/** 我的历史产品反馈列表响应（GET /api/support-feedback/mine） */
export interface ProductFeedbackListResponse {
  total: number;
  items: ProductFeedbackItem[];
}

/* ==================== Phase 5A/5B Copilot 类型契约 ==================== */

export type CopilotActionType =
  | "auto"
  | "search"
  | "job_diagnose"
  | "tailor_resume"
  | "skill_gap"
  | "interview_sprint"
  | "question_star"
  | "mock_interview"
  | "cover_letter"
  | "general_qa";

export interface SearchContext {
  city: string | null;
  category: string | null;
  job_type: string | null;
  published_within_days: number | null;
  max_internship_months: number | null;
  source_platform: string | null;
  keyword: string | null;
}

export interface SearchContextPatch {
  city?: string | null;
  category?: string | null;
  job_type?: string | null;
  published_within_days?: number | null;
  max_internship_months?: number | null;
  source_platform?: string | null;
  keyword?: string | null;
}

export interface CopilotChatRequest {
  session_id?: string | null;
  message?: string;
  action_type: CopilotActionType;
  job_id?: string | null;
  resume_id?: string | null;
  company_name?: string | null;
  question_id?: string | null;
  mock_question?: string | null;
  draft_text?: string | null;
  search_patch?: SearchContextPatch | null;
  include_study_plan?: boolean;
  is_followup?: boolean;
  reset_mock?: boolean;
}

export interface CopilotStatusEvent {
  stage: string;
  message: string;
  session_id: string;
}

export interface CopilotDeltaEvent {
  text: string;
}

export interface QuotaEventPayload {
  credits: number;
  free_daily_advanced_remaining: number;
  used_free_daily_quota: boolean;
  daily_llm_calls: number;
  daily_quota_limit: number;
  free_daily_basic_remaining?: number;
  free_daily_basic_limit?: number;
  used_credit_rollover?: boolean;
  is_unlimited?: boolean;
  notice?: string | null;
}

export interface CopilotDoneEvent {
  session_id: string;
  action_type: CopilotActionType;
}

export interface CopilotErrorEvent {
  code: string;
  error_code?: string;
  status: number;
  message: string;
  reason?: string;
  credits?: number;
  required_credits?: number;
  free_daily_advanced_remaining?: number;
  daily_llm_calls?: number;
  daily_quota_limit?: number;
}

export interface ZeroResultRelaxOption {
  field: string;
  label: string;
  current_value: unknown;
  resulting_count: number;
  apply_patch: SearchContextPatch;
}

export interface ZeroResultCardPayload {
  card_type: "zero_result";
  current_context: Partial<SearchContext>;
  total_matched: number;
  message: string;
  relaxation_options: ZeroResultRelaxOption[];
}

export interface SearchResultSummaryItem {
  job_id: string;
  title: string;
  company_name: string | null;
  city: string | null;
  category: string | null;
  salary_raw: string | null;
  days_since_published: number | null;
}

export interface SearchResultCardPayload {
  card_type: "search_results";
  current_context: Partial<SearchContext>;
  total_matched: number;
  items: SearchResultSummaryItem[];
  exploration_suggestions: string[];
}

export interface JobDiagnoseCardPayload {
  card_type: "job_diagnose";
  job_id: string;
  title: string;
  company_name: string | null;
  match_percent: number;
  matched_skills: string[];
  missing_required_skills: string[];
  missing_preferred_skills: string[];
  gate_summary: Array<{
    dimension: string;
    status: GateStatus;
    jd_requirement?: string | null;
    user_value?: string | null;
    reason?: string;
  }>;
}

export interface ResumeDiffItem {
  original_text: string;
  suggested_text: string;
  matched_jd_evidence: string;
  reason: string;
  fact_check_passed: boolean;
  blocked_terms: string[];
  warning: string | null;
}

export interface ResumeDiffCardPayload {
  card_type: "resume_diff";
  job_id: string | null;
  resume_id: string | null;
  all_checks_passed: boolean;
  items: ResumeDiffItem[];
}

export interface SkillGapItem {
  skill_name: string;
  required_count: number;
  valid_job_count: number;
  ratio: number;
}

export interface SkillGapResponse {
  triggered: boolean;
  valid_job_count: number;
  threshold_min_jobs: number;
  threshold_min_required: number;
  items: SkillGapItem[];
  message: string | null;
}

export interface SkillGapStudyDay {
  day: string;
  focus: string;
  tasks: string[];
}

export interface SkillGapCardPayload {
  card_type: "skill_gap";
  triggered: boolean;
  valid_job_count: number;
  items: SkillGapItem[];
  study_plan: SkillGapStudyDay[];
}

export interface InterviewSprintItem {
  rank: number;
  topic: string;
  risk_level: "high" | "medium" | "low";
  source_hint: string;
  prep_action: string;
}

export interface InterviewSprintCardPayload {
  card_type: "interview_sprint";
  company_name: string;
  question_count_used: number;
  items: InterviewSprintItem[];
}

export interface QuestionStarCardPayload {
  card_type: "question_star";
  question_text: string;
  situation: string;
  task: string;
  action: string;
  result: string;
  followup_questions: string[];
}

export interface MockInterviewCardPayload {
  card_type: "mock_interview";
  round: number;
  max_rounds: number;
  is_final: boolean;
  already_completed: boolean;
  interviewer_prompt: string;
  score: number | null;
  strengths: string[];
  missed_points: string[];
  summary: string;
}

export interface CoverLetterCardPayload {
  card_type: "cover_letter";
  job_id?: string | null;
  job_title?: string | null;
  company_name?: string | null;
  recipient_email?: string | null;
  subject_template: string;
  body: string;
  placeholders_used: string[];
  is_polished: boolean;
  notice: string;
}

export type CopilotCardPayload =
  | ZeroResultCardPayload
  | SearchResultCardPayload
  | JobDiagnoseCardPayload
  | ResumeDiffCardPayload
  | SkillGapCardPayload
  | InterviewSprintCardPayload
  | QuestionStarCardPayload
  | MockInterviewCardPayload
  | CoverLetterCardPayload;

export interface SessionStateResponse {
  session_id: string;
  version: number;
  search_context: Partial<SearchContext>;
  mock_interview_state: Record<string, unknown> | null;
}

/* ==================== Phase 5C/5J JWT 认证与邮箱验证码类型契约 ==================== */

export type EmailCodePurpose = "register" | "login" | "reset_password";

export interface SendCodeRequest {
  email: string;
  purpose: EmailCodePurpose;
}

export interface SendCodeResponse {
  message: string;
  cooldown_seconds: number;
  expires_in_seconds: number;
}

export interface AuthRegisterRequest {
  email: string;
  password: string;
  code: string;
  nickname?: string;
  remember_me?: boolean;
}

export interface AuthLoginRequest {
  email: string;
  password: string;
  remember_me?: boolean;
}

export interface LoginCodeRequest {
  email: string;
  code: string;
  remember_me?: boolean;
}

export interface ResetPasswordRequest {
  email: string;
  code: string;
  new_password: string;
}

export interface MessageResponse {
  message: string;
}

export interface AuthMeResponse {
  id: string;
  email: string;
  nickname: string;
  email_verified?: boolean;
  onboarding_completed: boolean;
  role?: "user" | "admin";
  is_unlimited?: boolean;
  plan_tier: string;
  credits: number;
  free_daily_advanced_remaining: number;
  daily_llm_calls: number;
  daily_quota_limit: number;
  free_daily_basic_remaining?: number;
  free_daily_basic_limit?: number;
  education_level: string | null;
  graduation_cohort: string | null;
  target_cities: string[];
  target_categories: string[];
  target_job_types: string[];
  available_months: number | null;
  expected_salary_min: number | null;
  contact_name: string | null;
  contact_email: string | null;
  contact_phone: string | null;
}

export interface AuthTokenResponse {
  access_token: string;
  token_type: "bearer";
  expires_in: number;
  user: AuthMeResponse;
}

/* ==================== Phase 5I 管理员双轨审核台类型契约 ==================== */

export type AdminStatusFilter = "pending" | "approved" | "rejected" | "all";
export type AdminReviewDecision = "approve" | "reject";

export interface AdminPendingSummary {
  pending_feedback_count: number;
  pending_interview_count: number;
  total_pending: number;
}

export interface AdminReviewDecisionRequest {
  decision: AdminReviewDecision;
  admin_reply?: string | null;
}

export interface AdminFeedbackItem {
  id: string;
  user_id: string;
  submitter_email: string | null;
  submitter_nickname: string | null;
  category: ProductFeedbackCategory;
  details: string;
  want_email_followup: boolean;
  contact_email: string | null;
  page_context: string | null;
  status: string;
  admin_reply: string | null;
  rewarded_credits: number;
  reviewed_by: string | null;
  reviewed_at: string | null;
  created_at: string;
}

export interface AdminFeedbackListResponse {
  total: number;
  pending_count: number;
  items: AdminFeedbackItem[];
}

export interface AdminFeedbackReviewResponse extends AdminFeedbackItem {
  submitter_credits: number;
}

export interface AdminInterviewItem {
  id: string;
  user_id: string;
  submitter_email: string | null;
  submitter_nickname: string | null;
  company_name: string;
  job_title: string;
  interview_round: InterviewRound | string;
  question_type: InterviewQuestionType | string;
  question_text: string;
  answer_hint: string | null;
  status: string;
  admin_reply: string | null;
  rewarded_credits: number;
  reviewed_by: string | null;
  reviewed_at: string | null;
  created_at: string;
}

export interface AdminInterviewListResponse {
  total: number;
  pending_count: number;
  items: AdminInterviewItem[];
}

export interface AdminInterviewReviewResponse extends AdminInterviewItem {
  submitter_credits: number;
}

/* ==================== 统一公开点数策略类型契约 ==================== */

export interface CreditsPolicyRule {
  key: string;
  label: string;
  cost_credits: number;
  unit: string;
  free_daily_trial_eligible: boolean;
}

export interface CreditsPolicyResponse {
  initial_credits: number;
  free_daily_advanced_quota: number;
  feedback_reward_credits: number;
  interview_reward_credits: number;
  rules: CreditsPolicyRule[];
}

/* ==================== 管理员站内运营数据看板类型契约 ==================== */

export type AnalyticsRangeDays = 7 | 14 | 30;
export type AIFeatureKey =
  | "resume_parse"
  | "job_match"
  | "copilot_chat"
  | "mock_interview";

export interface PageViewTrackRequest {
  visitor_id: string;
  path: string;
}

export interface AnalyticsKpiSummary {
  today_pv: number;
  yesterday_pv: number;
  today_uv: number;
  yesterday_uv: number;
  total_users: number;
  today_new_users: number;
  active_users_7d: number;
  today_ai_calls: number;
  ai_calls_7d: number;
  period_ai_calls: number;
  active_jobs_count: number;
  enabled_sources_count: number;
}

export interface DailyTrafficPoint {
  date: string;
  pv: number;
  uv: number;
}

export interface DailyAIBreakdown {
  resume_parse: number;
  job_match: number;
  copilot_chat: number;
  mock_interview: number;
}

export interface DailyGrowthAndAIPoint {
  date: string;
  new_users: number;
  ai_calls: number;
  ai_breakdown: DailyAIBreakdown;
}

export interface TopPageItem {
  path: string;
  pv: number;
  uv: number;
}

export interface AIFeatureTotalItem {
  feature: AIFeatureKey;
  label: string;
  total_calls: number;
  success_calls: number;
  error_calls: number;
  success_rate: number;
  avg_latency_ms: number | null;
}

export interface JobPoolSourceItem {
  source_platform: string;
  display_name: string;
  active_jobs: number;
}

export interface JobPoolCategoryItem {
  category: string;
  label: string;
  active_jobs: number;
}

export interface JobPoolSummary {
  total_active_jobs: number;
  enabled_sources_count: number;
  by_source: JobPoolSourceItem[];
  by_category: JobPoolCategoryItem[];
}

export interface AdminAnalyticsOverviewResponse {
  days: number;
  timezone: string;
  generated_at: string;
  kpis: AnalyticsKpiSummary;
  daily_traffic: DailyTrafficPoint[];
  daily_growth_and_ai: DailyGrowthAndAIPoint[];
  top_pages: TopPageItem[];
  ai_feature_totals: AIFeatureTotalItem[];
  job_pool_summary: JobPoolSummary;
}
