export const API_BASE_URL = "http://localhost:8000";

export const CATEGORIES = {
  chuyen_nganh_dao_tao: "Chuyên ngành đào tạo",
  quy_che_hoc_vu: "Quy chế học vụ",
  huong_dan_thu_tuc: "Hướng dẫn thủ tục",
  thong_bao_ke_hoach: "Thông báo kế hoạch",
};
export type Category = keyof typeof CATEGORIES;

const labels: Record<string, string> = {
  ready: "Sẵn sàng tải",
  waiting_upload: "Chờ tải lên",
  uploading: "Đang tải lên",
  queued: "Chờ trích xuất",
  extracting: "Đang trích xuất",
  pending_review: "Chờ kiểm duyệt",
  committing: "Đang nạp Neo4j",
  committed: "Đã nạp",
  completed: "Đã nạp",
  failed: "Lỗi xử lý",
  superseded: "Đã trích xuất lại",
  deleted: "Đã xóa",
};

export function statusLabel(status: string) {
  return labels[status] ?? status;
}

export function formatBytes(bytes: number) {
  if (bytes < 1024) return bytes + " B";
  const megabytes = bytes >= 1024 * 1024;
  return new Intl.NumberFormat("vi", { maximumFractionDigits: 1 }).format(bytes / (megabytes ? 1024 * 1024 : 1024)) +
    (megabytes ? " MB" : " KB");
}

export function StatusBadge({ status }: { status: string }) {
  const color = status === "committed" ? "bg-emerald-50 text-emerald-800" :
    status === "pending_review" ? "bg-amber-50 text-amber-900" :
    status === "failed" ? "bg-red-50 text-red-800" :
    ["uploading", "extracting", "committing"].includes(status) ? "bg-blue-50 text-blue-800" : "bg-slate-100 text-slate-700";
  return <span className={"inline-flex whitespace-nowrap rounded-full px-2.5 py-1 text-xs font-semibold " + color}>{statusLabel(status)}</span>;
}

const stages = ["Tải lên", "Trích xuất", "Duyệt", "Nạp"];
const stageByStatus: Record<string, number> = { uploading: 0, queued: 1, extracting: 1, pending_review: 2, committing: 3, committed: 4 };

export function StageProgress({ status, percent, expanded = false }: { status: string; percent?: number; expanded?: boolean }) {
  const stage = stageByStatus[status] ?? -1;
  const label = statusLabel(status) + (status === "uploading" && percent != null ? " " + percent + "%" : "");
  return (
    <div className="min-w-28">
      <div role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100}
        aria-valuenow={status === "uploading" ? percent : status === "committed" ? 100 : undefined}
        aria-valuetext={label} className="grid grid-cols-4 gap-1.5">
        {stages.map((title, index) => {
          const active = index === stage;
          const busy = active && ["uploading", "extracting", "committing"].includes(status);
          const tone = index < stage ? "bg-emerald-500" :
            active && status === "pending_review" ? "bg-amber-400" :
            active && status === "queued" ? "bg-slate-300" : "bg-slate-200";
          return (
            <div key={title} title={title} className={"relative h-1.5 overflow-hidden rounded-full " + tone}>
              {busy && (
                <span aria-hidden="true" className={"block h-full rounded-full bg-blue-500 " +
                  (status === "uploading" && percent != null ? "" : "w-1/2 motion-safe:animate-pulse")}
                  style={status === "uploading" && percent != null ? { width: percent + "%" } : undefined} />
              )}
            </div>
          );
        })}
      </div>
      {expanded && (
        <div aria-hidden="true" className="mt-1 grid grid-cols-4 gap-1.5 text-[11px] text-slate-500">
          {stages.map((title, index) => <span key={title} className={index === stage ? "font-semibold text-slate-800" : undefined}>{title}</span>)}
        </div>
      )}
    </div>
  );
}
