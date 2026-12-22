import * as React from "react";
import { AnimatePresence, motion } from "framer-motion";
import { CheckCircle2, Info, X, AlertTriangle } from "lucide-react";

import { cn } from "@/lib/utils";

export type ToastVariant = "default" | "success" | "warning" | "error";

export interface ToastItem {
  id: string;
  title: string;
  description?: string;
  variant?: ToastVariant;
  durationMs?: number;
  action?: {
    label: string;
    onClick: () => void;
  };
}

interface ToastContextValue {
  toast: (item: Omit<ToastItem, "id">) => void;
  dismiss: (id: string) => void;
}

const ToastContext = React.createContext<ToastContextValue | null>(null);

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = React.useState<ToastItem[]>([]);
  const timersRef = React.useRef<Map<string, number>>(new Map());

  const dismiss = React.useCallback((id: string) => {
    const t = timersRef.current.get(id);
    if (t !== undefined) {
      window.clearTimeout(t);
      timersRef.current.delete(id);
    }
    setItems((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const toast = React.useCallback(
    (incoming: Omit<ToastItem, "id">) => {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      const full: ToastItem = {
        ...incoming,
        id,
        variant: incoming.variant ?? "default",
        durationMs: incoming.durationMs ?? 3800,
      };
      setItems((prev) => [...prev.slice(-3), full]);
      const timer = window.setTimeout(() => dismiss(id), full.durationMs);
      timersRef.current.set(id, timer);
    },
    [dismiss],
  );

  React.useEffect(() => {
    const timers = timersRef.current;
    return () => {
      timers.forEach((t) => window.clearTimeout(t));
      timers.clear();
    };
  }, []);

  const value = React.useMemo(() => ({ toast, dismiss }), [toast, dismiss]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        aria-live="polite"
        className="pointer-events-none fixed bottom-5 right-5 z-[100] flex flex-col gap-2.5 w-[360px] max-w-[calc(100vw-32px)]"
      >
        <AnimatePresence initial={false}>
          {items.map((item) => (
            <motion.div
              key={item.id}
              layout
              initial={{ opacity: 0, y: 16, scale: 0.96 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 10, scale: 0.96 }}
              transition={{ duration: 0.22, ease: [0.22, 1, 0.36, 1] }}
              className={cn(
                "pointer-events-auto rounded-xl border bg-white px-4 py-3 shadow-lg flex items-start gap-3",
                item.variant === "success" && "border-emerald-200",
                item.variant === "warning" && "border-amber-200",
                item.variant === "error" && "border-red-200",
                item.variant === "default" && "border-hairline",
              )}
            >
              <div className="mt-0.5 shrink-0">
                {item.variant === "success" && (
                  <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                )}
                {item.variant === "warning" && (
                  <AlertTriangle className="h-4 w-4 text-amber-600" />
                )}
                {item.variant === "error" && (
                  <AlertTriangle className="h-4 w-4 text-red-600" />
                )}
                {item.variant === "default" && (
                  <Info className="h-4 w-4 text-slate-500" />
                )}
              </div>
              <div className="flex-1 min-w-0">
                <div className="text-xs font-semibold text-slate-900">
                  {item.title}
                </div>
                {item.description && (
                  <p className="mt-0.5 text-[11px] leading-relaxed text-slate-500">
                    {item.description}
                  </p>
                )}
                {item.action && (
                  <button
                    type="button"
                    onClick={() => {
                      item.action?.onClick();
                      dismiss(item.id);
                    }}
                    className="mt-1.5 inline-flex items-center rounded-md bg-mint-50 px-2.5 py-1 text-[11px] font-semibold text-ink-800 hover:bg-mint-500/25 transition-colors"
                  >
                    {item.action.label}
                  </button>
                )}
              </div>
              <button
                type="button"
                aria-label="关闭通知"
                onClick={() => dismiss(item.id)}
                className="shrink-0 rounded-md p-0.5 text-slate-400 hover:bg-slate-100 hover:text-slate-700"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const ctx = React.useContext(ToastContext);
  if (!ctx) {
    throw new Error("useToast must be used within a ToastProvider");
  }
  return ctx;
}
