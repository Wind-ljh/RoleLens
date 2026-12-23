export const JOB_CATEGORY_LABELS: Record<string, string> = {
  tech_rd: "技术研发",
  product_design: "产品与设计",
  ops_marketing: "运营与市场",
  finance_accounting: "金融与财会",
  legal_hr_admin: "法务、人力与职能",
  engineering_mfg: "工程与制造",
  education_research: "教育与科研",
  bio_pharma: "医药与生物",
  media_content: "传媒与内容",
  general_management: "综合管培与公共服务",
  uncategorized: "其他方向",
};

export function formatJobCategory(value: string | null | undefined): string {
  if (!value) return "岗位方向见详情";
  return JOB_CATEGORY_LABELS[value] ?? value;
}
