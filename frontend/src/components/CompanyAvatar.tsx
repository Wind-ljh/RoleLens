import { cn } from "@/lib/utils";

const PALETTES: ReadonlyArray<string> = [
  "bg-emerald-50 text-emerald-800 border-emerald-200/80",
  "bg-sky-50 text-sky-900 border-sky-200/80",
  "bg-indigo-50 text-indigo-900 border-indigo-200/80",
  "bg-amber-50 text-amber-900 border-amber-200/80",
  "bg-violet-50 text-violet-900 border-violet-200/80",
  "bg-slate-100 text-slate-800 border-slate-200",
];

function hashString(input: string): number {
  let h = 0;
  for (let i = 0; i < input.length; i += 1) {
    h = (h * 31 + input.charCodeAt(i)) >>> 0;
  }
  return h;
}

function pickInitials(name: string | null | undefined): string {
  const cleaned = (name ?? "")
    .trim()
    .replace(/^(中国|国家)/, "")
    .replace(/(有限公司|有限责任公司|股份有限公司|科技|网络|信息|集团)$/, "");
  if (!cleaned) return "岗";
  if (/^[A-Za-z0-9]/.test(cleaned)) {
    return cleaned.slice(0, 2).toUpperCase();
  }
  return cleaned.slice(0, 2);
}

export interface CompanyAvatarProps {
  name: string | null | undefined;
  size?: "sm" | "md" | "lg";
  className?: string;
}

export function CompanyAvatar({
  name,
  size = "md",
  className,
}: CompanyAvatarProps) {
  const label = pickInitials(name);
  const palette = PALETTES[hashString(name ?? "jobpilot") % PALETTES.length];
  const sizeCls =
    size === "sm"
      ? "h-10 w-10 rounded-lg text-xs"
      : size === "lg"
        ? "h-14 w-14 rounded-2xl text-sm"
        : "h-12 w-12 rounded-xl text-[13px]";

  return (
    <div
      aria-hidden="true"
      className={cn(
        "shrink-0 border font-bold tracking-tight flex items-center justify-center select-none",
        palette,
        sizeCls,
        className,
      )}
    >
      {label}
    </div>
  );
}
