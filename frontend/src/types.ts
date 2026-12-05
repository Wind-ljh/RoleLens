export interface HealthStatus {
  status: string;
  database: string;
  pgvector_enabled: boolean;
}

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
  created_at: string;
  source_platforms: string[];
  primary_source_url: string | null;
}

export interface JobListResponse {
  total: number;
  page: number;
  page_size: number;
  items: JobListItem[];
}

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

export interface JobDetail extends JobListItem {
  employment_type: string | null;
  degree_requirement: string | null;
  recruitment_batch: string | null;
  graduation_cohort: string | null;
  salary_min: number | null;
  salary_max: number | null;
  description_clean: string;
  updated_at: string;
  sources: LinkedSourceItem[];
}
