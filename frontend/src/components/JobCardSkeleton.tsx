import { Skeleton } from "@/components/ui/skeleton";

export function JobCardSkeleton() {
  return (
    <div className="bg-white rounded-2xl border border-hairline p-4 md:p-5 flex flex-col md:flex-row items-stretch justify-between gap-4 md:gap-5">
      <div className="flex-1 flex flex-col justify-between gap-4 min-w-0">
        <div className="flex items-start gap-4">
          <Skeleton className="h-12 w-12 rounded-xl shrink-0" />
          <div className="flex-1 flex flex-col gap-2">
            <div className="flex items-center gap-2">
              <Skeleton className="h-4 w-14 rounded-full" />
              <Skeleton className="h-4 w-20 rounded-full" />
            </div>
            <Skeleton className="h-5 w-3/4 rounded-md" />
            <Skeleton className="h-3.5 w-1/3 rounded-md" />
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2 md:pl-16">
          <Skeleton className="h-3.5 w-2/3" />
          <Skeleton className="h-3.5 w-1/2" />
          <Skeleton className="h-3.5 w-1/2" />
          <Skeleton className="h-3.5 w-2/3" />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-hairline/70 md:pl-16">
          <div className="flex gap-1.5">
            <Skeleton className="h-5 w-16 rounded-md" />
            <Skeleton className="h-5 w-20 rounded-md" />
            <Skeleton className="h-5 w-14 rounded-md" />
          </div>
          <div className="flex gap-2">
            <Skeleton className="h-8 w-8 rounded-full" />
            <Skeleton className="h-8 w-8 rounded-full" />
            <Skeleton className="h-8 w-24 rounded-full" />
            <Skeleton className="h-8 w-20 rounded-full" />
          </div>
        </div>
      </div>

      <Skeleton className="h-24 w-full md:h-auto md:w-[184px] shrink-0 rounded-2xl opacity-75" />
    </div>
  );
}
