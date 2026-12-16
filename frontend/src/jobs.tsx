import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { getJSON, postJSON } from "./api";
import type { Layout, LayoutJob } from "./types";

/* The user's layout simulations. There are no accounts yet, so the browser keeps
   the ids of the simulations it sent; the API only returns those. While one is
   waiting or running, its status is asked every 2 seconds, and a notification
   tells the user when it starts and when its report is ready. */

const STORAGE_KEY = "cergy-twin-layout-jobs";
const POLL_MS = 2000;

export interface Toast {
  id: number;
  tone: "info" | "success" | "error";
  title: string;
  body?: string;
  link?: { href: string; label: string };
}

interface Jobs {
  jobs: LayoutJob[];
  submit: (layout: Layout, level: string, includeAi: boolean) => Promise<LayoutJob>;
  forget: (id: string) => void;
  toasts: Toast[];
  dismiss: (id: number) => void;
}

const JobsContext = createContext<Jobs | null>(null);

const storedIds = (): string[] => {
  try {
    const ids = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "[]");
    return Array.isArray(ids) ? ids.filter((x) => typeof x === "string") : [];
  } catch {
    return [];
  }
};

export const minutes = (s: number) => (s < 90 ? `about ${Math.max(10, Math.round(s / 10) * 10)} seconds`
  : `about ${Math.round(s / 60)} minutes`);

export function JobsProvider({ children }: { children: ReactNode }) {
  const [ids, setIds] = useState<string[]>(storedIds);
  const [jobs, setJobs] = useState<LayoutJob[]>([]);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const previous = useRef<Record<string, LayoutJob["status"]>>({});
  const nextToast = useRef(1);

  const toast = useCallback((t: Omit<Toast, "id">) => {
    const id = nextToast.current++;
    setToasts((all) => [...all, { ...t, id }]);
    if (t.tone !== "error") window.setTimeout(() => setToasts((all) => all.filter((x) => x.id !== id)), 9000);
  }, []);

  useEffect(() => localStorage.setItem(STORAGE_KEY, JSON.stringify(ids)), [ids]);

  // load the jobs, then keep asking while one is waiting or running
  useEffect(() => {
    if (ids.length === 0) {
      setJobs([]);
      return;
    }
    let timer = 0;
    let stopped = false;
    const load = async () => {
      try {
        const list = await getJSON<LayoutJob[]>("/layouts/jobs", { ids: ids.join(",") });
        if (stopped) return;
        list.sort((a, b) => b.created_at.localeCompare(a.created_at));
        for (const j of list) {
          const before = previous.current[j.id];
          if (before && before !== j.status) {
            if (j.status === "done")
              toast({ tone: "success", title: "Your report is ready",
                body: `The ${j.level === "peak" ? "peak-hour" : "off-peak"} simulation of your layout is finished.`,
                link: { href: `#report/${j.id}`, label: "Open the report" } });
            if (j.status === "failed") toast({ tone: "error", title: "The simulation failed", body: j.error ?? "" });
          }
          previous.current[j.id] = j.status;
        }
        setJobs(list);
        if (list.some((j) => j.status === "queued" || j.status === "running")) timer = window.setTimeout(load, POLL_MS);
      } catch {
        if (!stopped) timer = window.setTimeout(load, POLL_MS * 3);   // the API restarted: try again
      }
    };
    load();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [ids, toast]);

  const submit = useCallback(async (layout: Layout, level: string, includeAi: boolean) => {
    const job = await postJSON<LayoutJob>("/layouts/jobs", { layout, level, include_ai: includeAi });
    previous.current[job.id] = job.status;
    setIds((all) => [job.id, ...all.filter((x) => x !== job.id)]);
    toast({
      tone: "info",
      title: "We're simulating your layout",
      body: job.position && job.position > 1
        ? `It is number ${job.position} in line, ready in ${minutes(job.wait_s ?? job.estimate_s)}.`
        : `It will be ready in ${minutes(job.estimate_s)}. You can keep using the dashboard.`,
    });
    return job;
  }, [toast]);

  const forget = useCallback((id: string) => setIds((all) => all.filter((x) => x !== id)), []);
  const dismiss = useCallback((id: number) => setToasts((all) => all.filter((x) => x.id !== id)), []);

  return <JobsContext.Provider value={{ jobs, submit, forget, toasts, dismiss }}>{children}</JobsContext.Provider>;
}

export function useJobs(): Jobs {
  const value = useContext(JobsContext);
  if (!value) throw new Error("useJobs must be used inside JobsProvider");
  return value;
}

/** The notifications, bottom right; screen readers hear them. */
export function Toasts() {
  const { toasts, dismiss } = useJobs();
  return (
    <div className="toasts" aria-live="polite">
      {toasts.map((t) => (
        <div key={t.id} className={`toast toast-${t.tone}`} role={t.tone === "error" ? "alert" : "status"}>
          <div className="toast-text">
            <p className="toast-title">{t.title}</p>
            {t.body && <p className="toast-body">{t.body}</p>}
            {t.link && <a className="toast-link" href={t.link.href} onClick={() => dismiss(t.id)}>{t.link.label}</a>}
          </div>
          <button type="button" className="toast-close" aria-label="Close" onClick={() => dismiss(t.id)}>×</button>
        </div>
      ))}
    </div>
  );
}
