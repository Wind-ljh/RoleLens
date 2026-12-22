import { cn } from "@/lib/utils";

type BrandLogoSize = "xs" | "sm" | "md" | "lg";

const SIZE_CLASSES: Record<BrandLogoSize, string> = {
  xs: "w-6 h-6 rounded-md",
  sm: "w-7 h-7 rounded-lg",
  md: "w-9 h-9 rounded-xl",
  lg: "w-12 h-12 rounded-2xl",
};

export interface BrandLogoProps {
  size?: BrandLogoSize;
  className?: string;
}

/**
 * 职镜 RoleLens 统一品牌图标组件。
 */
export function BrandLogo({ size = "sm", className }: BrandLogoProps) {
  return (
    <img
      src="/logo.png"
      alt="职镜 RoleLens"
      className={cn(
        SIZE_CLASSES[size],
        "object-cover border border-emerald-950/10 shadow-sm shrink-0 select-none",
        className,
      )}
    />
  );
}
