import { cn } from "@/lib/utils";

type BrandLogoSize = "xs" | "sm" | "md" | "lg";

const SIZE_CLASSES: Record<BrandLogoSize, string> = {
  xs: "w-6 h-6",
  sm: "w-8 h-8",
  md: "w-10 h-10",
  lg: "w-12 h-12",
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
      src="/logo-mark.png?v=3"
      alt="职镜 RoleLens"
      className={cn(
        SIZE_CLASSES[size],
        "object-contain shrink-0 select-none",
        className,
      )}
    />
  );
}
