"use client";

import { useEffect, useRef, useState } from "react";
import { FileText, Loader2, UploadCloud, X } from "lucide-react";
import type { ReviewTarget } from "./IngestionReview";
import { API_BASE_URL, CATEGORIES, type Category, formatBytes, StageProgress, StatusBadge } from "./workflow";

type Item = {
  id: string;
  file: File;
  category: Category;
  status: string;
  percent?: number;
  jobId?: string;
  error?: string;
  warningCount?: number;
};

type UploadResult = { job_id?: string; status: string; detail?: string };
const maxBytes = 50 * 1024 * 1024;
const activeStatuses = new Set(["queued", "extracting", "committing"]);
const input = "rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm disabled:bg-slate-50";

function uploadFile(data: FormData, token: string, requests: Set<XMLHttpRequest>, onProgress: (percent: number) => void) {
  return new Promise<UploadResult>((resolve, reject) => {
    const request = new XMLHttpRequest();
    requests.add(request);
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(Math.min(100, Math.round(100 * event.loaded / event.total)));
    };
    request.open("POST", API_BASE_URL + "/graph/upload");
    request.timeout = 300000;
    request.setRequestHeader("Authorization", "Bearer " + token);
    request.responseType = "json";
    request.onload = () => {
      const result = request.response as UploadResult | null;
      if (request.status === 401) reject(new Error("unauthorized"));
      else if (request.status < 200 || request.status >= 300 || !result?.job_id) {
        reject(new Error(typeof result?.detail === "string" ? result.detail : "Máy chủ không xác nhận đã nhận PDF."));
      } else resolve(result);
    };
    request.onerror = () => reject(new Error("Mất kết nối khi tải PDF."));
    request.ontimeout = () => reject(new Error("Tải lên quá thời gian chờ. Có thể thử lại."));
    request.onabort = () => reject(new DOMException("Upload aborted", "AbortError"));
    request.onloadend = () => requests.delete(request);
    request.send(data);
  });
}

export default function UploadPanel({
  onReview, onDocumentChange, onUnauthorized, committedWarnings,
}: {
  onReview: (target: ReviewTarget) => void;
  onDocumentChange: () => void;
  onUnauthorized: () => void;
  committedWarnings: ReadonlyMap<string, number>;
}) {
  const [items, setItems] = useState<Item[]>([]);
  const [defaultCategory, setDefaultCategory] = useState<Category>("chuyen_nganh_dao_tao");
  const [autoCommit, setAutoCommit] = useState(false);
  const [forceReingest, setForceReingest] = useState(false);
  const [sending, setSending] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [message, setMessage] = useState("");
  const [pollError, setPollError] = useState("");
  const fileField = useRef<HTMLInputElement>(null);
  const requests = useRef(new Set<XMLHttpRequest>());
  const batchLocked = useRef(false);
  const ids = [...new Set(items.filter((item) => item.jobId && activeStatuses.has(item.status)).map((item) => item.jobId))].join(",");

  useEffect(() => {
    const active = requests.current;
    return () => active.forEach((request) => request.abort());
  }, []);

  useEffect(() => {
    if (!ids) return;
    const controller = new AbortController();
    const token = localStorage.getItem("token");
    if (!token) return;
    let timer: number;
    const poll = async () => {
      let unavailable = false;
      let settled = false;
      for (const id of ids.split(",")) {
        try {
          const res = await fetch(API_BASE_URL + "/graph/jobs/" + id, {
            headers: { Authorization: "Bearer " + token }, cache: "no-store", signal: controller.signal,
          });
          if (res.status === 401) {
            onUnauthorized();
            return;
          }
          if (!res.ok) throw new Error("Status unavailable");
          const job = await res.json() as { status: string; error?: string; result?: { warnings?: string[] } };
          if (controller.signal.aborted) return;
          setItems((previous) => previous.map((item) => item.jobId === id ? {
            ...item, status: job.status, error: job.error, warningCount: job.result?.warnings?.length,
          } : item));
          settled ||= !activeStatuses.has(job.status);
        } catch {
          unavailable = true;
        }
      }
      if (!controller.signal.aborted) {
        if (settled) onDocumentChange();
        setPollError(unavailable ? "Chưa cập nhật được trạng thái. Hệ thống đang thử lại." : "");
        timer = window.setTimeout(poll, 2200);
      }
    };
    timer = window.setTimeout(poll, 500);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [ids, onDocumentChange, onUnauthorized]);

  const chooseFiles = (files: FileList) => {
    const selected = Array.from(files);
    const valid = selected.filter((file) => file.name.toLowerCase().endsWith(".pdf") && file.size > 0 && file.size <= maxBytes);
    setMessage(valid.length < selected.length ? "Chỉ nhận PDF có dung lượng từ 1 byte đến 50 MB." : "");
    setItems((previous) => {
      const next = [...previous];
      for (const file of valid) {
        const id = [file.name, file.size, file.lastModified].join(":");
        if (!next.some((item) => item.id === id)) next.push({ id, file, category: defaultCategory, status: "ready" });
      }
      return next;
    });
  };

  const update = (id: string, patch: Partial<Item>) => {
    setItems((previous) => previous.map((item) => item.id === id ? { ...item, ...patch } : item));
  };

  const candidates = items.filter((item) => item.status === "ready" || (item.status === "failed" && !committedWarnings.has(item.jobId ?? "")));
  const start = async () => {
    if (!candidates.length || batchLocked.current) return;
    const token = localStorage.getItem("token");
    if (!token) {
      onUnauthorized();
      return;
    }
    batchLocked.current = true;
    setSending(true);
    setMessage("");
    const activeIds = new Set(candidates.map((item) => item.id));
    setItems((previous) => previous.map((item) => activeIds.has(item.id) ?
      { ...item, status: "waiting_upload", error: undefined, jobId: undefined, warningCount: undefined, percent: undefined } : item));
    let cursor = 0;
    const sendNext = async () => {
      while (cursor < candidates.length) {
        const item = candidates[cursor++];
        update(item.id, { status: "uploading" });
        const data = new FormData();
        data.append("file", item.file);
        data.append("category", item.category);
        data.append("auto_commit", String(autoCommit));
        data.append("force_reingest", String(forceReingest));
        try {
          const result = await uploadFile(data, token, requests.current, (percent) => update(item.id, { percent }));
          update(item.id, { status: result.status === "completed" ? "committed" : result.status, jobId: result.job_id });
          onDocumentChange();
        } catch (error) {
          if (error instanceof DOMException && error.name === "AbortError") return;
          if (error instanceof Error && error.message === "unauthorized") {
            onUnauthorized();
            return;
          }
          update(item.id, { status: "failed", error: error instanceof Error ? error.message : "Tải lên thất bại." });
        }
      }
    };
    try {
      await Promise.all(Array.from({ length: Math.min(3, candidates.length) }, sendNext));
    } finally {
      batchLocked.current = false;
      setSending(false);
    }
  };

  const resolved = items.map((item) => {
    const warningCount = committedWarnings.get(item.jobId ?? "");
    return warningCount === undefined ? item : { ...item, status: "committed", warningCount };
  });
  const reviewCount = resolved.filter((item) => item.status === "pending_review").length;
  const completedCount = resolved.filter((item) => item.status === "committed").length;
  const failedCount = resolved.filter((item) => item.status === "failed").length;

  return (
    <div className="space-y-5">
      <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-6" aria-labelledby="add-doc-heading">
        <h2 id="add-doc-heading" className="text-lg font-semibold">Thêm tài liệu</h2>
        <div className="mt-4 grid gap-4 lg:grid-cols-[1fr_1.35fr]">
          <div className="space-y-4">
            <label className="flex flex-col gap-1.5 text-sm font-medium">
              Loại tài liệu mặc định
              <select className={input} value={defaultCategory} onChange={(event) => {
                const category = event.target.value as Category;
                setDefaultCategory(category);
                setItems((previous) => previous.map((item) => item.status === "ready" && item.category === defaultCategory ? { ...item, category } : item));
              }}>
                {Object.entries(CATEGORIES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={!autoCommit} disabled={sending} onChange={(event) => setAutoCommit(!event.target.checked)} />
              Duyệt trước khi nạp Neo4j
            </label>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={forceReingest} disabled={sending} onChange={(event) => setForceReingest(event.target.checked)} />
              Trích xuất lại nếu PDF đã có
            </label>
          </div>
          <div onDragOver={(event) => { event.preventDefault(); setDragOver(true); }}
            onDragLeave={(event) => {
              if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragOver(false);
            }}
            onDrop={(event) => { event.preventDefault(); setDragOver(false); chooseFiles(event.dataTransfer.files); }}
            className={"flex min-h-36 flex-col items-center justify-center gap-2 rounded-xl border-2 border-dashed px-4 py-5 text-center " +
              (dragOver ? "border-blue-600 bg-blue-50" : "border-slate-300 bg-slate-50")}>
            <UploadCloud aria-hidden="true" className="text-blue-700" size={24} />
            <button type="button" onClick={() => fileField.current?.click()} className="text-sm font-semibold text-blue-800 hover:underline">Chọn PDF</button>
            <p className="text-xs text-slate-600">Kéo thả nhiều file tại đây · tối đa 50 MB mỗi file</p>
            <input ref={fileField} type="file" multiple accept=".pdf,application/pdf" aria-label="Chọn nhiều tài liệu PDF" className="sr-only"
              onChange={(event) => { if (event.target.files) chooseFiles(event.target.files); event.target.value = ""; }} />
          </div>
        </div>
        {message && <p role="alert" className="mt-4 text-sm text-amber-900">{message}</p>}
      </section>

      <section aria-labelledby="upload-queue-heading" className="rounded-2xl border border-slate-200 bg-white shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-5 py-4">
          <div>
            <h2 id="upload-queue-heading" className="font-semibold">Tiến trình tải tài liệu</h2>
            {resolved.length > 0 && (
              <p className="mt-1 text-xs text-slate-600" aria-live="polite">
                {resolved.length} file · {reviewCount} chờ duyệt · {completedCount} đã nạp · {failedCount} lỗi
              </p>
            )}
          </div>
          <button type="button" disabled={sending || !candidates.length} onClick={() => void start()}
            className="inline-flex items-center gap-2 rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-800 disabled:opacity-50">
            {sending ? <Loader2 aria-hidden="true" className="animate-spin" size={16} /> : <UploadCloud aria-hidden="true" size={16} />}
            {sending ? "Đang gửi tài liệu…" : "Tải lên và trích xuất" + (candidates.length ? " (" + candidates.length + ")" : "")}
          </button>
        </div>

        {pollError && ids && <p role="status" className="px-5 pt-3 text-sm text-amber-900">{pollError}</p>}
        {!resolved.length ? <p className="p-5 text-sm text-slate-600">Chưa chọn tài liệu.</p> : (
          <ul className="divide-y divide-slate-200">
            {resolved.map((item) => {
              const configurable = item.status === "ready" || item.status === "failed";
              const reviewable = item.jobId && ["pending_review", "committed"].includes(item.status);
              return (
                <li key={item.id} className="grid gap-3 px-5 py-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] md:items-start">
                  <div className="flex min-w-0 items-start gap-2.5">
                    <FileText aria-hidden="true" size={19} className="mt-0.5 shrink-0 text-slate-500" />
                    <div className="min-w-0">
                      <p className="break-words text-sm font-semibold">{item.file.name}</p>
                      <p className="mt-1 text-xs text-slate-600">{formatBytes(item.file.size)}</p>
                      {configurable ? (
                        <select aria-label={"Loại tài liệu " + item.file.name} className={input + " mt-2 max-w-full py-1"}
                          value={item.category} onChange={(event) => update(item.id, { category: event.target.value as Category })}>
                          {Object.entries(CATEGORIES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                        </select>
                      ) : <p className="mt-1 text-xs text-slate-600">{CATEGORIES[item.category]}</p>}
                    </div>
                  </div>
                  <div className="space-y-2">
                    <div className="flex flex-wrap items-center gap-2" aria-live="polite">
                      <StatusBadge status={item.status} />
                      {item.status === "uploading" && item.percent != null && (
                        <span className="text-xs text-slate-600">{item.percent === 100 ? "Đang xác nhận" : item.percent + "%"}</span>
                      )}
                      {!!item.warningCount && <span className="text-xs text-amber-900">{item.warningCount} cảnh báo</span>}
                    </div>
                    <StageProgress status={item.status} percent={item.percent} expanded />
                    {item.error && <p className="break-words text-xs text-red-700">{item.error}</p>}
                  </div>
                  {reviewable && item.jobId ? (
                    <button type="button" onClick={() => onReview({ jobId: item.jobId!, filename: item.file.name, status: item.status })}
                      className="justify-self-start rounded-lg border border-blue-200 px-3 py-1.5 text-sm font-semibold text-blue-800 hover:bg-blue-50">
                      {item.status === "pending_review" ? "Kiểm duyệt" : "Xem chi tiết"}
                    </button>
                  ) : configurable && (
                    <button type="button" aria-label={"Bỏ " + item.file.name} onClick={() => setItems((previous) => previous.filter((entry) => entry.id !== item.id))}
                      className="justify-self-start rounded-lg p-2 text-slate-500 hover:bg-slate-100"><X size={17} /></button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}
