"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ChevronLeft, ChevronRight, ClipboardCheck, FileText, Files, Layers3, LogOut, Plus, RefreshCw, Search, Trash2 } from "lucide-react";
import IngestionReview, { type ReviewTarget } from "./IngestionReview";
import UploadPanel from "./UploadPanel";
import { API_BASE_URL, CATEGORIES, type Category, formatBytes, StageProgress, StatusBadge } from "./workflow";

type Filter = "all" | "processing" | "pending_review" | "committed" | "failed";
type DocumentRow = {
  doc_id: string;
  filename: string;
  category: Category;
  file_size: number;
  status: string;
  updated_at: string;
  job_id: string | null;
  has_staging: boolean;
  warning_count: number | null;
  review_note_count: number;
  error: string | null;
};
type DocumentList = { documents: DocumentRow[]; total: number; summary: Record<Filter, number> };
const pageSize = 20;
const filters: { value: Filter; label: string }[] = [
  { value: "all", label: "Tất cả trạng thái" },
  { value: "processing", label: "Đang xử lý" },
  { value: "pending_review", label: "Chờ duyệt" },
  { value: "committed", label: "Đã nạp" },
  { value: "failed", label: "Lỗi" },
];
const metrics = [
  { key: "all", label: "Tài liệu PDF", icon: Files, tone: "bg-blue-50 text-blue-800" },
  { key: "processing", label: "Đang xử lý", icon: Layers3, tone: "bg-sky-50 text-sky-800" },
  { key: "pending_review", label: "Chờ duyệt", icon: ClipboardCheck, tone: "bg-amber-50 text-amber-900" },
  { key: "committed", label: "Đã nạp", icon: FileText, tone: "bg-emerald-50 text-emerald-800" },
] as const;
const updateDate = new Intl.DateTimeFormat("vi-VN", { dateStyle: "short", timeStyle: "short", timeZone: "Asia/Bangkok" });

export default function AdminDashboard() {
  const router = useRouter();
  const [section, setSection] = useState<"documents" | "upload">("documents");
  const [list, setList] = useState<DocumentList | null>(null);
  const [listError, setListError] = useState("");
  const [refreshing, setRefreshing] = useState(true);
  const [filter, setFilter] = useState<Filter>("all");
  const [searchInput, setSearchInput] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(0);
  const [refresh, setRefresh] = useState(0);
  const [notice, setNotice] = useState<{ text: string; error?: boolean } | null>(null);
  const [reviewTarget, setReviewTarget] = useState<ReviewTarget | null>(null);
  const [committedWarnings, setCommittedWarnings] = useState<ReadonlyMap<string, number>>(new Map());
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const onUnauthorized = useCallback(() => {
    localStorage.removeItem("token");
    router.replace("/admin/login");
  }, [router]);
  const reload = useCallback(() => setRefresh((value) => value + 1), []);

  useEffect(() => {
    const token = localStorage.getItem("token");
    if (!token) {
      onUnauthorized();
      return;
    }
    const controller = new AbortController();
    const params = new URLSearchParams({ q: query, status: filter, limit: String(pageSize), offset: String(page * pageSize) });
    let timer: number;
    const load = async (showLoading: boolean) => {
      if (showLoading) setRefreshing(true);
      let nextInterval = 6000;
      try {
        const res = await fetch(API_BASE_URL + "/graph/documents?" + params, {
          headers: { Authorization: "Bearer " + token }, cache: "no-store", signal: controller.signal,
        });
        if (res.status === 401) {
          onUnauthorized();
          return;
        }
        if (!res.ok) throw new Error("Không tải được danh sách tài liệu.");
        const updated = await res.json() as DocumentList;
        if (controller.signal.aborted) return;
        if (page > 0 && page * pageSize >= updated.total) {
          setPage(Math.max(0, Math.ceil(updated.total / pageSize) - 1));
          return;
        }
        setList(updated);
        setListError("");
        nextInterval = updated.summary.processing ? 2200 : updated.summary.pending_review ? 4500 : 8000;
      } catch (error) {
        if (!controller.signal.aborted) setListError(error instanceof Error ? error.message : "Không tải được danh sách tài liệu.");
      } finally {
        if (!controller.signal.aborted) {
          setRefreshing(false);
          timer = window.setTimeout(() => void load(false), nextInterval);
        }
      }
    };
    void load(true);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [filter, onUnauthorized, page, query, refresh]);

  const changeFilter = (value: Filter) => {
    setFilter(value);
    setPage(0);
  };

  const remove = async (doc: DocumentRow) => {
    if (deletingId || !window.confirm("Xóa dữ liệu đã nạp của «" + doc.filename + "» khỏi Neo4j?")) return;
    const token = localStorage.getItem("token");
    if (!token) { onUnauthorized(); return; }
    setDeletingId(doc.doc_id);
    setNotice(null);
    try {
      const res = await fetch(API_BASE_URL + "/graph/documents/" + doc.doc_id, {
        method: "DELETE", headers: { Authorization: "Bearer " + token },
      });
      if (res.status === 401) { onUnauthorized(); return; }
      if (!res.ok) {
        const data = await res.json().catch(() => null);
        throw new Error(typeof data?.detail === "string" ? data.detail : "Không xóa được tài liệu.");
      }
      setNotice({ text: "Đã xóa dữ liệu khỏi Neo4j." });
      reload();
    } catch (error) {
      setNotice({ text: error instanceof Error ? error.message : "Không xóa được tài liệu.", error: true });
    } finally {
      setDeletingId(null);
    }
  };

  const total = list?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / pageSize));

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-2.5">
            <div className="rounded-xl bg-blue-700 p-2 text-white"><Layers3 aria-hidden="true" size={20} /></div>
            <span className="font-bold">CICTBot Admin</span>
          </div>
          <div className="flex items-center gap-2 sm:gap-4">
            <Link href="/" className="rounded-lg px-2 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-100">Chatbot</Link>
            <button type="button" onClick={onUnauthorized} className="inline-flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-100">
              <LogOut aria-hidden="true" size={16} /> Đăng xuất
            </button>
          </div>
        </div>
        <nav aria-label="Mục quản trị" className="mx-auto flex max-w-7xl gap-5 px-4 sm:px-6">
          <button type="button" onClick={() => setSection("documents")} aria-current={section === "documents" ? "page" : undefined}
            className={"border-b-2 px-1 py-2.5 text-sm font-semibold " + (section === "documents" ? "border-blue-700 text-blue-800" : "border-transparent text-slate-600")}>
            Tài liệu
          </button>
          <button type="button" onClick={() => setSection("upload")} aria-current={section === "upload" ? "page" : undefined}
            className={"inline-flex items-center gap-1.5 border-b-2 px-1 py-2.5 text-sm font-semibold " + (section === "upload" ? "border-blue-700 text-blue-800" : "border-transparent text-slate-600")}>
            <Plus aria-hidden="true" size={16} /> Thêm tài liệu
          </button>
        </nav>
      </header>

      <main className="mx-auto max-w-7xl space-y-5 px-4 py-6 sm:px-6">
        {notice && (
          <div role={notice.error ? "alert" : "status"} className={"rounded-lg border px-4 py-3 text-sm " +
            (notice.error ? "border-red-200 bg-red-50 text-red-800" : "border-emerald-200 bg-emerald-50 text-emerald-800")}>
            {notice.text}
          </div>
        )}
        {section === "documents" && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">Tài liệu hệ thống</h1>
              <button type="button" onClick={() => setSection("upload")}
                className="inline-flex items-center gap-2 rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-800">
                <Plus aria-hidden="true" size={18} /> Thêm PDF
              </button>
            </div>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              {metrics.map(({ key, label, icon: Icon, tone }) => (
                <button key={key} type="button" onClick={() => changeFilter(key)} aria-pressed={filter === key}
                  className={"flex items-center gap-3 rounded-xl border bg-white p-3 text-left shadow-sm sm:p-4 " +
                    (filter === key ? "border-blue-300 ring-1 ring-blue-100" : "border-slate-200 hover:border-blue-300")}>
                  <span className={"rounded-lg p-2 " + tone}><Icon aria-hidden="true" size={19} /></span>
                  <span>
                    <span className="block text-xs font-medium text-slate-600 sm:text-sm">{label}</span>
                    <span className="block text-xl font-semibold tabular-nums">{list?.summary[key] ?? "—"}</span>
                  </span>
                </button>
              ))}
            </div>

            <section aria-labelledby="documents-heading" className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-4 py-3 sm:px-5">
                <h2 id="documents-heading" className="font-semibold">Danh sách PDF</h2>
                <div className="flex flex-wrap items-center gap-2">
                  <form role="search" onSubmit={(event) => {
                    event.preventDefault();
                    setPage(0);
                    const next = searchInput.trim();
                    if (next === query) reload();
                    else setQuery(next);
                  }} className="flex min-w-0 items-center rounded-lg border border-slate-300 bg-white">
                    <input type="search" value={searchInput} onChange={(event) => setSearchInput(event.target.value)}
                      aria-label="Tìm theo tên PDF" placeholder="Tìm theo tên PDF"
                      className="min-w-0 max-w-44 rounded-l-lg px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-blue-300" />
                    <button type="submit" aria-label="Tìm tài liệu" className="rounded-r-lg px-2.5 py-2 text-slate-600 hover:bg-slate-100">
                      <Search size={17} />
                    </button>
                  </form>
                  <select aria-label="Lọc theo trạng thái" value={filter} onChange={(event) => changeFilter(event.target.value as Filter)}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-sm">
                    {filters.map((item) => <option value={item.value} key={item.value}>{item.label}</option>)}
                  </select>
                  <button type="button" onClick={reload} disabled={refreshing} aria-label="Làm mới danh sách"
                    className="rounded-lg border border-slate-300 px-2.5 py-2 text-slate-600 hover:bg-slate-100 disabled:opacity-50">
                    <RefreshCw size={17} className={refreshing ? "motion-safe:animate-spin" : undefined} />
                  </button>
                </div>
              </div>
              {listError && <p role="alert" className="border-b border-red-100 bg-red-50 px-5 py-3 text-sm text-red-800">{listError}</p>}
              {refreshing && (
                <div role="progressbar" aria-label="Đang tải danh sách PDF" className="h-1 overflow-hidden bg-blue-50">
                  <div className="h-full w-1/3 rounded-full bg-blue-500 motion-safe:animate-pulse" />
                </div>
              )}
              {list?.documents.length ? (
                <div className="overflow-x-auto">
                  <table aria-busy={refreshing} className="w-full min-w-[830px] text-left text-sm">
                    <thead className="bg-slate-50 text-xs text-slate-600">
                      <tr>
                        <th scope="col" className="w-16 px-4 py-3 text-right font-semibold">STT</th>
                        {["Tệp PDF", "Loại tài liệu", "Trạng thái", "Cập nhật", "Thao tác"].map((header) => (
                          <th scope="col" key={header} className="px-5 py-3 font-semibold">{header}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {list.documents.map((doc, index) => {
                        const jobId = doc.job_id;
                        const reviewable = jobId && doc.has_staging && ["pending_review", "committed", "failed"].includes(doc.status);
                        return (
                          <tr key={doc.doc_id} className="align-top hover:bg-slate-50/60">
                            <td className="px-4 py-3 text-right tabular-nums text-slate-600">{page * pageSize + index + 1}</td>
                            <th scope="row" className="max-w-sm px-5 py-3">
                              <div className="flex items-start gap-2.5">
                                <FileText aria-hidden="true" className="mt-0.5 shrink-0 text-slate-500" size={18} />
                                <div className="min-w-0">
                                  <p className="break-words font-semibold">{doc.filename}</p>
                                  <p className="mt-1 text-xs font-normal text-slate-600">{formatBytes(doc.file_size)}</p>
                                </div>
                              </div>
                            </th>
                            <td className="px-5 py-3 text-slate-700">{CATEGORIES[doc.category] ?? doc.category}</td>
                            <td className="min-w-40 px-5 py-3">
                              <div className="space-y-2" aria-live="polite">
                                <div className="flex flex-wrap items-center gap-2">
                                  <StatusBadge status={doc.status} />
                                  {([
                                    [doc.warning_count ?? 0, "cảnh báo", "text-amber-900"],
                                    [doc.review_note_count ?? 0, "ghi chú", "text-blue-800"],
                                  ] as const).map(([count, label, color]) => count > 0 && (
                                    jobId && doc.has_staging ? (
                                      <button key={label} type="button" className={"text-xs underline-offset-2 hover:underline " + color}
                                        onClick={() => setReviewTarget({ jobId, filename: doc.filename, status: doc.status, focusMessages: true })}>
                                        {count} {label}
                                      </button>
                                    ) : <span key={label} className={"text-xs " + color}>{count} {label}</span>
                                  ))}
                                </div>
                                <StageProgress status={doc.status} />
                                {doc.error && <p className="max-w-56 break-words text-xs text-red-700">{doc.error}</p>}
                              </div>
                            </td>
                            <td className="whitespace-nowrap px-5 py-3 text-slate-600">
                              <time dateTime={doc.updated_at}>{updateDate.format(new Date(doc.updated_at))}</time>
                            </td>
                            <td className="px-5 py-3">
                              <div className="flex flex-wrap items-center gap-2">
                                {jobId && (
                                  <button type="button"
                                    onClick={() => setReviewTarget({ jobId, filename: doc.filename, status: doc.status, pdfOnly: !reviewable })}
                                    className={"whitespace-nowrap rounded-lg px-3 py-1.5 text-sm font-semibold " +
                                      (doc.status === "pending_review" ? "bg-blue-50 text-blue-800 hover:bg-blue-100" : "border border-slate-300 text-slate-700 hover:bg-slate-100")}>
                                    {reviewable ? doc.status === "pending_review" ? "Kiểm duyệt" : "Xem chi tiết" : "Xem PDF"}
                                  </button>
                                )}
                                {doc.status === "committed" && (
                                  <button type="button" onClick={() => void remove(doc)} disabled={deletingId !== null}
                                    aria-label={"Xóa " + doc.filename + " khỏi Neo4j"} title="Xóa khỏi Neo4j"
                                    className="rounded-lg p-2 text-slate-500 hover:bg-red-50 hover:text-red-700 disabled:opacity-50">
                                    <Trash2 size={16} />
                                  </button>
                                )}
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : !refreshing && !listError ? (
                <div className="px-5 py-10 text-center text-sm text-slate-600">
                  <p>{query || filter !== "all" ? "Không có PDF phù hợp." : "Chưa có tài liệu PDF trên hệ thống."}</p>
                  {!query && filter === "all" && (
                    <button type="button" className="mt-2 font-semibold text-blue-800 hover:underline" onClick={() => setSection("upload")}>Thêm PDF đầu tiên</button>
                  )}
                </div>
              ) : null}
              {total > 0 && (
                <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 px-5 py-3 text-xs text-slate-600">
                  <p>{page * pageSize + 1}–{Math.min((page + 1) * pageSize, total)} / {total} PDF</p>
                  {pages > 1 && (
                    <div className="flex items-center gap-2">
                      <button type="button" aria-label="Trang trước" disabled={page === 0 || refreshing} onClick={() => setPage(page - 1)}
                        className="rounded-md border border-slate-300 p-1 disabled:opacity-40"><ChevronLeft size={17} /></button>
                      <span>Trang {page + 1} / {pages}</span>
                      <button type="button" aria-label="Trang sau" disabled={page + 1 >= pages || refreshing} onClick={() => setPage(page + 1)}
                        className="rounded-md border border-slate-300 p-1 disabled:opacity-40"><ChevronRight size={17} /></button>
                    </div>
                  )}
                </footer>
              )}
            </section>
          </>
        )}
        <div hidden={section !== "upload"}>
          <UploadPanel onReview={setReviewTarget} onDocumentChange={reload} onUnauthorized={onUnauthorized} committedWarnings={committedWarnings} />
        </div>
      </main>

      {reviewTarget && (
        <IngestionReview key={reviewTarget.jobId} target={reviewTarget} apiUrl={API_BASE_URL} onClose={() => setReviewTarget(null)}
          onSaved={reload} onCommitted={(result) => {
            setCommittedWarnings((current) => new Map(current).set(reviewTarget.jobId, result.warnings?.length ?? 0));
            setNotice({ text: "Đã nạp " + reviewTarget.filename + " vào Neo4j." });
            setReviewTarget(null);
            reload();
          }} />
      )}
    </div>
  );
}
