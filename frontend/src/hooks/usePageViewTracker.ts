import { useEffect, useRef } from "react";
import { useLocation } from "react-router-dom";

import { trackPageViewSilent } from "@/lib/api";

const VISITOR_STORAGE_KEY = "rolelens_visitor_id";

function generateVisitorId(): string {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
  } catch {
    // Fall through to deterministic-format random fallback
  }
  return `rl-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

export function getOrCreateVisitorId(): string {
  try {
    const existing = window.localStorage.getItem(VISITOR_STORAGE_KEY);
    if (existing && existing.trim().length >= 4) {
      return existing.trim().slice(0, 64);
    }
    const created = generateVisitorId().slice(0, 64);
    window.localStorage.setItem(VISITOR_STORAGE_KEY, created);
    return created;
  } catch {
    return generateVisitorId().slice(0, 64);
  }
}

/**
 * Silently reports public route transitions to `/api/analytics/pageview`.
 * Automatically ignores `/admin*` pages and avoids duplicate fires on re-renders.
 */
export function usePageViewTracker(): void {
  const { pathname } = useLocation();
  const lastReportedRef = useRef<string | null>(null);

  useEffect(() => {
    const cleanPath = (pathname || "/").trim();
    if (cleanPath === "/admin" || cleanPath.startsWith("/admin/")) {
      lastReportedRef.current = cleanPath;
      return;
    }
    if (lastReportedRef.current === cleanPath) {
      return;
    }
    lastReportedRef.current = cleanPath;
    const visitorId = getOrCreateVisitorId();
    trackPageViewSilent(visitorId, cleanPath);
  }, [pathname]);
}
