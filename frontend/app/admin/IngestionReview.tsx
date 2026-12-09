"use client";

import { useEffect, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, ExternalLink, Info, Loader2, Plus, X } from "lucide-react";
import { StageProgress } from "./workflow";

type StagingNode = {
  id: string;
  label: string;
  properties: Record<string, unknown>;
  text: string;
  extracted_by: string;
};
type StagingEdge = { source: string; target: string; type: string };
type MissingCourseWarning = { warning: string; page: number; row: number; name: string };
type StagingPayload = {
  category: string;
  nodes: StagingNode[];
  edges: StagingEdge[];
  warnings: string[];
  review_notes?: string[];
  resolved_warnings?: string[];
  missing_course_warnings?: MissingCourseWarning[];
};
type Catalog = {
  majors: { id: string; name: string; english_name: string; aliases: string[] }[];
  units: { id: string; name: string }[];
};

export type ReviewTarget = { jobId: string; filename: string; status: string; pdfOnly?: boolean; focusMessages?: boolean };
type CommitResult = { nodes: number; edges: number; warnings?: string[] };

const courseFields = [
  ["ten_hp", "Tên học phần"],
  ["so_tin_chi", "Tín chỉ"],
  ["so_tiet_ly_thuyet", "Tiết lý thuyết"],
  ["so_tiet_thuc_hanh", "Tiết thực hành"],
  ["mo_ta", "Mô tả học phần"],
  ["don_vi_giang_day", "Đơn vị giảng dạy"],
  ["noi_dung_tien_quyet", "Học phần tiên quyết"],
  ["noi_dung_song_hanh", "Học phần song hành"],
  ["yeu_cau_hoc_phan", "Yêu cầu học phần trong PDF"],
  ["hoc_ky", "Học kỳ"],
  ["ghi_chu", "Ghi chú"],
] as const;
type CourseField = (typeof courseFields)[number][0];
type CourseEdits = Partial<Record<CourseField, string>>;
type NewCourse = {
  ma_hp: string;
  ten_hp: string;
  so_tin_chi: string;
  group_id: string | null;
  trang_nguon: number | null;
  warning?: string;
};
type ProgramField = "major_id" | "unit_id" | "khoa" | "loai_hinh" | "tong_tin_chi" | "thoi_gian_dao_tao" | "ngon_ngu";
type ProgramEdits = Partial<Record<ProgramField, string>>;

const programFields = [
  ["khoa", "Khóa tuyển sinh", "number", "1"],
  ["tong_tin_chi", "Tổng số tín chỉ", "number", "1"],
  ["thoi_gian_dao_tao", "Thời gian đào tạo (năm)", "number", "0.1"],
  ["ngon_ngu", "Ngôn ngữ giảng dạy", "text", undefined],
] as const;

const sourceLabels: Record<string, string> = {
  rule_based: "Theo mẫu",
  llm_fallback: "LLM bổ sung",
  llm_postprocess: "LLM hiệu chỉnh",
  manual: "Đã chỉnh tay",
};

const inputClass = "mt-1 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm font-normal text-slate-900 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-100 read-only:bg-slate-50 disabled:bg-slate-50";

async function requireSuccess(response: Response, fallback: string) {
  if (response.ok) return;
  const body = await response.json().catch(() => null);
  const detail = body?.detail;
  throw new Error(typeof detail === "string" ? detail : fallback);
}

function getCourseValue(node: StagingNode, field: CourseField, edges: StagingEdge[]) {
  const relation = field === "noi_dung_tien_quyet" ? "YEU_CAU_TIEN_QUYET" :
    field === "noi_dung_song_hanh" ? "CO_THE_SONG_HANH" : "";
  return String(node.properties[field] ?? (relation ?
    edges.filter((edge) => edge.source === node.id && edge.type === relation).map((edge) => edge.target).join(", ") : ""));
}

function CourseDetails({ course, groups, edges, changes, editable, onChange, onClose, onJump }: {
  course: StagingNode;
  groups: string[];
  edges: StagingEdge[];
  changes: CourseEdits;
  editable: boolean;
  onChange: (field: CourseField, value: string) => void;
  onClose: () => void;
  onJump?: (page: number) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);
  const tablePage = Number(course.properties.trang_nguon);
  const detailPage = Number(course.properties.trang_mo_ta);

  return (
    <dialog ref={dialog} aria-labelledby="course-detail-title"
      onCancel={(event) => { event.preventDefault(); onClose(); }}
      className="fixed inset-0 m-auto max-h-[90dvh] w-[calc(100%-1rem)] max-w-2xl overflow-hidden rounded-2xl bg-white text-slate-900 shadow-xl backdrop:bg-slate-950/50">
      <div className="flex max-h-[90dvh] flex-col">
        <header className="flex items-start justify-between gap-4 border-b border-slate-200 px-5 py-4 sm:px-6">
          <div>
            <h3 id="course-detail-title" className="text-lg font-bold">Chi tiết học phần {course.id}</h3>
            {!!groups.length && <p className="mt-1 text-sm text-slate-600">{groups.join(" · ")}</p>}
          </div>
          <button type="button" onClick={onClose} aria-label="Đóng chi tiết học phần"
            className="rounded-lg p-2 text-slate-500 hover:bg-slate-100"><X size={20} /></button>
        </header>
        <div className="overflow-auto px-5 py-4 sm:px-6">
          {onJump && (
            <div className="mb-4 flex flex-wrap gap-2">
              {tablePage > 0 && (
                <button type="button" onClick={() => onJump(tablePage)}
                  className="inline-flex items-center gap-1.5 rounded-md bg-slate-100 px-2.5 py-1.5 text-xs font-medium text-blue-800 hover:bg-blue-100">
                  <ExternalLink size={13} /> Bảng học phần · trang {tablePage}
                </button>
              )}
              {detailPage > 0 && (
                <button type="button" onClick={() => onJump(detailPage)}
                  className="inline-flex items-center gap-1.5 rounded-md bg-slate-100 px-2.5 py-1.5 text-xs font-medium text-blue-800 hover:bg-blue-100">
                  <ExternalLink size={13} /> Mô tả · trang {detailPage}
                </button>
              )}
            </div>
          )}
          <div className="grid gap-3 sm:grid-cols-3">
            {courseFields.map(([field, label]) => {
              const value = changes[field] ?? getCourseValue(course, field, edges);
              const fullWidth = field === "ten_hp" || field === "don_vi_giang_day" ||
                field === "mo_ta" || field === "yeu_cau_hoc_phan" || field === "ghi_chu" || field.startsWith("noi_dung_");
              return (
                <label key={field} className={"text-sm font-medium text-slate-700 " + (fullWidth ? "sm:col-span-3" : "")}>
                  {label}
                  {field === "mo_ta" ? (
                    <textarea rows={6} value={value} readOnly={!editable} onChange={(event) => onChange(field, event.target.value)}
                      className={inputClass + " resize-y"} />
                  ) : (
                    <input value={value} readOnly={!editable} onChange={(event) => onChange(field, event.target.value)}
                      className={inputClass} />
                  )}
                </label>
              );
            })}
          </div>
        </div>
        <footer className="flex justify-end border-t border-slate-200 px-5 py-3 sm:px-6">
          <button type="button" onClick={onClose} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold hover:bg-slate-50">
            Đóng chi tiết
          </button>
        </footer>
      </div>
    </dialog>
  );
}

function AddCourseDialog({ warning, groups, codes, onAdd, onClose }: {
  warning: MissingCourseWarning | null;
  groups: StagingNode[];
  codes: Set<string>;
  onAdd: (course: NewCourse) => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  return (
    <dialog ref={dialog} aria-labelledby="add-course-title" onCancel={(event) => { event.preventDefault(); onClose(); }}
      className="fixed inset-0 m-auto max-h-[90dvh] w-[calc(100%-1rem)] max-w-lg overflow-y-auto rounded-2xl bg-white text-slate-900 shadow-xl backdrop:bg-slate-950/50">
      <form onSubmit={(event) => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        const code = String(data.get("ma_hp") ?? "").toUpperCase().replace(/\s/g, "");
        if (!/^[A-Z]{2,3}\d{3,4}[A-Z]*$/.test(code)) {
          setError("Nhập mã học phần hợp lệ, ví dụ XH032.");
          return;
        }
        if (codes.has(code)) {
          setError("Mã học phần đã có trong bản duyệt.");
          return;
        }
        const name = String(data.get("ten_hp") ?? "").trim();
        if (!name) {
          setError("Nhập tên học phần.");
          return;
        }
        onAdd({
          ma_hp: code, ten_hp: name,
          so_tin_chi: String(data.get("so_tin_chi") ?? "").trim(),
          group_id: String(data.get("group_id") ?? "") || null,
          trang_nguon: warning?.page ?? (Number(data.get("trang_nguon")) || null),
          warning: warning?.warning,
        });
      }}>
        <header className="flex items-start justify-between border-b border-slate-200 px-5 py-4">
          <div>
            <h3 id="add-course-title" className="text-lg font-bold">Thêm học phần</h3>
            {warning && <p className="mt-1 text-sm text-slate-600">Đối chiếu PDF · trang {warning.page}, dòng {warning.row}</p>}
          </div>
          <button type="button" onClick={onClose} aria-label="Đóng thêm học phần"
            className="rounded-lg p-2 text-slate-500 hover:bg-slate-100"><X size={20} /></button>
        </header>
        <div className="grid gap-3 px-5 py-4 sm:grid-cols-2">
          <label className="text-sm font-medium text-slate-700">
            Mã học phần <span className="text-red-700">*</span>
            <input name="ma_hp" required placeholder="XH032" className={inputClass} />
          </label>
          <label className="text-sm font-medium text-slate-700">
            Tín chỉ
            <input name="so_tin_chi" className={inputClass} />
          </label>
          <label className="text-sm font-medium text-slate-700 sm:col-span-2">
            Tên học phần <span className="text-red-700">*</span>
            <input name="ten_hp" required defaultValue={warning?.name.replace(/\s*\(\*\)\s*$/, "")} className={inputClass} />
          </label>
          <label className="text-sm font-medium text-slate-700 sm:col-span-2">
            Khối hoặc nhóm học phần
            <select name="group_id" className={inputClass}>
              <option value="">Thuộc chương trình · chưa phân nhóm</option>
              {groups.map((group) => <option key={group.id} value={group.id}>
                {String(group.properties.ten_khoi ?? group.properties.ten_nhom ?? group.properties.noi_dung_yeu_cau ?? group.id)}
              </option>)}
            </select>
          </label>
          {!warning && (
            <label className="text-sm font-medium text-slate-700">
              Trang PDF
              <input name="trang_nguon" type="number" min={1} className={inputClass} />
            </label>
          )}
          {error && <p role="alert" className="text-sm text-red-700 sm:col-span-2">{error}</p>}
        </div>
        <footer className="flex justify-end gap-2 border-t border-slate-200 px-5 py-3">
          <button type="button" onClick={onClose} className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold hover:bg-slate-50">
            Hủy
          </button>
          <button type="submit" className="rounded-lg bg-blue-700 px-3 py-2 text-sm font-semibold text-white hover:bg-blue-800">
            Thêm vào bản duyệt
          </button>
        </footer>
      </form>
    </dialog>
  );
}

export default function IngestionReview({ target, apiUrl, onClose, onSaved, onCommitted }: {
  target: ReviewTarget;
  apiUrl: string;
  onClose: () => void;
  onSaved: (warnings: string[], counts: CommitResult) => void;
  onCommitted: (result: CommitResult) => void;
}) {
  const [payload, setPayload] = useState<StagingPayload | null>(null);
  const [catalog, setCatalog] = useState<Catalog>({ majors: [], units: [] });
  const [catalogError, setCatalogError] = useState("");
  const [programEdits, setProgramEdits] = useState<ProgramEdits>({});
  const [courseEdits, setCourseEdits] = useState<Record<string, CourseEdits>>({});
  const [newCourses, setNewCourses] = useState<NewCourse[]>([]);
  const [addCourse, setAddCourse] = useState<{ warning: MissingCourseWarning | null } | null>(null);
  const [textEdits, setTextEdits] = useState<Record<string, string>>({});
  const [selectedCourse, setSelectedCourse] = useState("");
  const [loading, setLoading] = useState(true);
  const [pdfUrl, setPdfUrl] = useState("");
  const [pdfError, setPdfError] = useState("");
  const [page, setPage] = useState({ number: 1, jump: 0 });
  const [filter, setFilter] = useState("");
  const [problemOnly, setProblemOnly] = useState(false);
  const [busy, setBusy] = useState<"save" | "commit" | null>(null);
  const [feedback, setFeedback] = useState<{ message: string; error: boolean } | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const extractionMessages = useRef<HTMLDivElement>(null);
  const focusedMessages = useRef(false);

  const base = apiUrl + "/graph/jobs/" + target.jobId;
  const editable = !target.pdfOnly && target.status === "pending_review";
  const isCurriculum = payload?.category === "chuyen_nganh_dao_tao";
  const dirty = !!(Object.keys(programEdits).length || Object.keys(courseEdits).length || Object.keys(textEdits).length || newCourses.length);

  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  useEffect(() => {
    const element = extractionMessages.current;
    if (!loading && target.focusMessages && !focusedMessages.current && element) {
      element.scrollIntoView({ block: "nearest" });
      element.focus({ preventScroll: true });
      focusedMessages.current = true;
    }
  }, [loading, payload, target.focusMessages]);

  useEffect(() => {
    const controller = new AbortController();
    const options = {
      headers: { Authorization: "Bearer " + localStorage.getItem("token") },
      signal: controller.signal,
    };
    let objectUrl: string | undefined;
    if (!target.pdfOnly) void (async () => {
      try {
        const response = await fetch(base + "/staging", options);
        await requireSuccess(response, "Không tải được dữ liệu trích xuất.");
        const staging = await response.json() as StagingPayload;
        if (controller.signal.aborted) return;
        setPayload(staging);
        if (staging.category === "chuyen_nganh_dao_tao") {
          try {
            const result = await fetch(apiUrl + "/graph/review-catalog", options);
            await requireSuccess(result, "Không tải được danh mục chuẩn.");
            const data = await result.json();
            if (!controller.signal.aborted) setCatalog(data);
          } catch {
            if (!controller.signal.aborted) setCatalogError("Không tải được danh mục chuẩn.");
          }
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          setFeedback({ message: error instanceof Error ? error.message : "Không tải được dữ liệu.", error: true });
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    })();
    void (async () => {
      try {
        const response = await fetch(base + "/pdf", options);
        await requireSuccess(response, "Không tải được PDF gốc.");
        const blob = await response.blob();
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setPdfUrl(objectUrl);
      } catch {
        if (!controller.signal.aborted) setPdfError("Không tải được PDF gốc.");
      }
    })();
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [apiUrl, base, target.pdfOnly]);

  const program = payload?.nodes.find((node) => node.label === "ChuongTrinhDaoTao");
  const major = payload?.nodes.find((node) => node.label === "Nganh");
  const organizationalIds = new Set(payload?.nodes.filter((node) =>
    ["Khoa", "BoMon", "Truong", "DonViChuaDoiChieu"].includes(node.label)
  ).map((node) => node.id));
  const managerId = payload?.edges.find((edge) => edge.source === program?.id && edge.type === "QUAN_LY_BOI")?.target ??
    payload?.edges.find((edge) => edge.source === major?.id && edge.type === "THUOC_VE" && organizationalIds.has(edge.target))?.target;
  const manager = payload?.nodes.find((node) => node.id === managerId);
  const unmatchedUnits = payload?.nodes.filter((node) => node.label === "DonViChuaDoiChieu" && node.id !== managerId) ?? [];
  const currentProgram: ProgramEdits = {
    ...Object.fromEntries(programFields.map(([field]) => [field, String(program?.properties[field] ?? "")])),
    major_id: catalog.majors.some((entry) => entry.id === major?.id) ? major?.id : "",
    unit_id: managerId ?? "",
    loai_hinh: String(program?.properties.loai_hinh ?? ""),
  };
  const form = { ...currentProgram, ...programEdits };
  const selectedMajor = catalog.majors.find((entry) => entry.id === form.major_id);
  const programId = form.major_id && Number(form.khoa) > 0 && form.loai_hinh ?
    [form.major_id, Number(form.khoa), form.loai_hinh === "Chất lượng cao" ? "CLC" : "STD"].join("_") : "";
  const draftByCode = new Map(newCourses.map((item) => [item.ma_hp, item]));
  const pendingWarnings = new Set(newCourses.map((item) => item.warning));
  const missingCourses = new Map(payload?.missing_course_warnings?.map((warning) => [warning.warning, warning]));
  const groupOptions = payload?.nodes.filter((node) => ["KhoiKienThuc", "NhomHocPhanTuChon", "YeuCauTuChon"].includes(node.label)) ?? [];
  const courseNodes: StagingNode[] = [
    ...(payload?.nodes.filter((node) => node.label === "HocPhan") ?? []),
    ...newCourses.map((item) => ({ id: item.ma_hp, label: "HocPhan", properties: {
      ten_hp: item.ten_hp, so_tin_chi: item.so_tin_chi, trang_nguon: item.trang_nguon,
    }, text: item.ten_hp, extracted_by: "manual" })),
  ];
  const course = courseNodes.find((item) => item.id === selectedCourse);
  const nodesById = new Map(payload?.nodes.map((node) => [node.id, node]));
  const groupsByCourse = new Map<string, string[]>();
  for (const edge of [...(payload?.edges ?? []), ...newCourses
    .filter((item) => item.group_id).map((item) => ({ source: item.group_id!, target: item.ma_hp, type: "GOM_HOC_PHAN" }))]) {
    if (edge.type !== "GOM_HOC_PHAN") continue;
    const group = nodesById.get(edge.source);
    const name = group?.properties.ten_nhom ?? group?.properties.noi_dung_yeu_cau ?? group?.properties.ten_khoi;
    if (typeof name === "string") groupsByCourse.set(edge.target, [...(groupsByCourse.get(edge.target) ?? []), name]);
  }
  const courseValue = (node: StagingNode, field: CourseField) =>
    courseEdits[node.id]?.[field] ?? getCourseValue(node, field, payload?.edges ?? []);
  const query = filter.trim().toLocaleLowerCase("vi");
  const displayedCourses = courseNodes.filter((node) =>
    (!problemOnly || !courseValue(node, "ten_hp") || !courseValue(node, "so_tin_chi") || node.extracted_by === "llm_fallback") &&
    (node.id + " " + courseValue(node, "ten_hp")).toLocaleLowerCase("vi").includes(query)
  );

  const jump = (number: number) => {
    setSelectedCourse("");
    setPage((previous) => ({ number, jump: previous.jump + 1 }));
  };

  const updateProgram = (field: ProgramField, value: string) => {
    setProgramEdits((previous) => {
      const next = { ...previous, [field]: value };
      if (value === currentProgram[field]) delete next[field];
      return next;
    });
    setFeedback(null);
  };

  const updateCourse = (node: StagingNode, field: CourseField, value: string) => {
    setCourseEdits((previous) => {
      const changes = { ...previous[node.id], [field]: value };
      if (value === getCourseValue(node, field, payload?.edges ?? [])) delete changes[field];
      const next = { ...previous, [node.id]: changes };
      if (!Object.keys(changes).length) delete next[node.id];
      return next;
    });
    setFeedback(null);
  };

  const close = () => {
    if (busy) return;
    if (dirty && !window.confirm("Bạn có chỉnh sửa chưa lưu. Đóng màn hình kiểm duyệt?")) return;
    onClose();
  };

  const save = async () => {
    if (!payload || busy || !dirty) return;
    setBusy("save");
    setFeedback(null);
    const programPatch = Object.fromEntries(Object.entries(programEdits).map(([field, value]) => [
      field, value === "" ? null : ["khoa", "tong_tin_chi", "thoi_gian_dao_tao"].includes(field) ? Number(value) : value,
    ]));
    const body = {
      ...(Object.keys(programPatch).length ? { program: programPatch } : {}),
      new_courses: newCourses,
      courses: courseEdits,
      texts: textEdits,
    };
    try {
      const response = await fetch(base + "/review", {
        method: "PATCH",
        headers: { Authorization: "Bearer " + localStorage.getItem("token"), "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      await requireSuccess(response, "Dữ liệu chưa hợp lệ. Kiểm tra lại nội dung trước khi lưu.");
      const result = await response.json() as { payload: StagingPayload };
      setPayload(result.payload);
      setProgramEdits({});
      setCourseEdits({});
      setNewCourses([]);
      setTextEdits({});
      setFeedback({ message: "Đã lưu chỉnh sửa.", error: false });
      onSaved(result.payload.warnings, { nodes: result.payload.nodes.length, edges: result.payload.edges.length });
    } catch (error) {
      setFeedback({ message: error instanceof Error ? error.message : "Lưu thất bại.", error: true });
    } finally {
      setBusy(null);
    }
  };

  const commit = async () => {
    if (!payload || dirty || busy) return;
    setBusy("commit");
    setFeedback(null);
    try {
      const response = await fetch(base + "/commit", {
        method: "POST",
        headers: { Authorization: "Bearer " + localStorage.getItem("token") },
      });
      await requireSuccess(response, "Không nạp được dữ liệu vào Neo4j.");
      onCommitted(await response.json());
    } catch (error) {
      setFeedback({ message: error instanceof Error ? error.message : "Nạp thất bại.", error: true });
    } finally {
      setBusy(null);
    }
  };

  return (
    <dialog ref={dialog} aria-labelledby="review-title" onCancel={(event) => { event.preventDefault(); close(); }}
      className="fixed inset-0 m-auto h-[94dvh] max-h-none w-[calc(100%-1rem)] max-w-[96rem] overflow-hidden rounded-2xl bg-white text-slate-900 shadow-xl backdrop:bg-slate-900/60 sm:w-[calc(100%-2rem)]">
      <section className="flex h-full flex-col">
        <header className="flex items-center justify-between gap-3 border-b border-slate-200 px-4 py-3 sm:px-6">
          <div className="min-w-0">
            <h2 id="review-title" className="text-lg font-bold">{target.pdfOnly ? "Xem PDF" : editable ? "Kiểm duyệt tài liệu" : "Chi tiết tài liệu"}</h2>
            <p className="truncate text-sm text-slate-600" title={target.filename}>{target.filename}</p>
          </div>
          <button type="button" onClick={close} disabled={!!busy} aria-label="Đóng kiểm duyệt"
            className="rounded-lg p-2 text-slate-500 hover:bg-slate-100 disabled:opacity-50"><X size={20} /></button>
        </header>

        {!target.pdfOnly && (loading || busy) && (
          <div className="border-b border-blue-100 bg-blue-50 px-4 py-2 text-sm text-blue-900 sm:px-6">
            <p className="flex items-center gap-2" role="status">
              <Loader2 aria-hidden="true" size={15} className="animate-spin" />
              {loading ? "Đang tải bản kiểm duyệt…" : busy === "save" ? "Đang lưu chỉnh sửa…" : "Đang tạo embedding và nạp vào Neo4j…"}
            </p>
            {busy === "commit" ? (
              <div className="mt-2 max-w-md"><StageProgress status="committing" expanded /></div>
            ) : (
              <div role="progressbar" aria-label={loading ? "Tải bản kiểm duyệt" : "Lưu chỉnh sửa"}
                className="mt-2 h-1 max-w-md overflow-hidden rounded-full bg-blue-100">
                <div className="h-full w-1/3 rounded-full bg-blue-500 motion-safe:animate-pulse" />
              </div>
            )}
          </div>
        )}

        <div className={target.pdfOnly ? "flex min-h-0 flex-1 flex-col" :
          "grid min-h-0 flex-1 grid-rows-[11rem_minmax(0,1fr)] lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] lg:grid-rows-1"}>
          <aside className="flex min-h-0 flex-1 flex-col border-b border-slate-200 bg-slate-100 lg:border-r lg:border-b-0">
            <div className="flex items-center justify-between px-4 py-2 text-sm font-semibold text-slate-700">
              <span>PDF gốc</span>
              {pdfUrl && <a href={pdfUrl} target="_blank" rel="noreferrer" className="text-blue-700 hover:underline">Mở PDF</a>}
            </div>
            {pdfUrl ? (
              <iframe key={page.jump} src={pdfUrl + "#page=" + page.number} title="PDF tài liệu gốc" className="min-h-0 w-full flex-1" />
            ) : (
              <p className="m-auto px-4 text-sm text-slate-600">{pdfError || "Đang tải PDF…"}</p>
            )}
          </aside>

          {!target.pdfOnly && <div className="min-h-0 min-w-0 space-y-5 overflow-auto p-4 sm:p-6">
            {payload && !!(payload.warnings.length || payload.review_notes?.length || payload.resolved_warnings?.length) && (
              <div ref={extractionMessages} tabIndex={-1} className="space-y-3 rounded-lg focus-visible:outline-2 focus-visible:outline-blue-600"
                aria-label="Thông tin trích xuất">
                {!!payload.warnings.length && (
                  <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-950">
                    <p className="flex items-center gap-2 font-semibold"><AlertTriangle size={16} /> {payload.warnings.length} cảnh báo cần rà soát</p>
                    <ul className="mt-2 max-h-60 divide-y divide-amber-200/70 overflow-y-auto pr-2">
                      {payload.warnings.map((warning, index) => {
                        const missing = missingCourses.get(warning);
                        return (
                          <li key={index} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2">
                            <span className="min-w-40 flex-1">{warning}</span>
                            {missing && pdfUrl && (
                              <button type="button" onClick={() => jump(missing.page)} className="text-xs font-semibold text-blue-800 hover:underline">
                                Trang {missing.page}
                              </button>
                            )}
                            {missing && editable && (pendingWarnings.has(warning) ? (
                              <span className="rounded bg-blue-100 px-2 py-1 text-xs font-medium text-blue-900">Đã thêm · chưa lưu</span>
                            ) : (
                              <button type="button" disabled={!!busy} onClick={() => {
                                jump(missing.page);
                                setAddCourse({ warning: missing });
                              }} className="inline-flex items-center gap-1 rounded-md bg-white px-2 py-1 text-xs font-semibold text-blue-800 hover:bg-blue-50 disabled:opacity-50">
                                <Plus aria-hidden="true" size={14} /> Thêm học phần
                              </button>
                            ))}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                )}
                {!!payload.resolved_warnings?.length && (
                  <details className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-950">
                    <summary className="cursor-pointer font-semibold">
                      <CheckCircle2 aria-hidden="true" className="mr-1.5 inline" size={16} />
                      {payload.resolved_warnings.length} cảnh báo đã xử lý
                    </summary>
                    <ul className="mt-2 max-h-48 space-y-1.5 overflow-y-auto pl-3">
                      {payload.resolved_warnings.map((warning, index) => (
                        <li key={index} className="flex items-start gap-2">
                          <CheckCircle2 aria-hidden="true" className="mt-0.5 shrink-0 text-emerald-700" size={14} /> {warning}
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
                {!!payload.review_notes?.length && (
                  <div className="rounded-lg border border-blue-200 bg-blue-50 p-3 text-sm text-blue-950">
                    <p className="flex items-center gap-2 font-semibold"><Info size={16} /> Ghi chú trích xuất</p>
                    <ul className="mt-1 list-disc space-y-1 pl-5">
                      {payload.review_notes.map((note, index) => <li key={index}>{note}</li>)}
                    </ul>
                  </div>
                )}
              </div>
            )}
            {isCurriculum && (
              <>
                <section aria-labelledby="program-review-title" className="rounded-xl border border-slate-200 p-4">
                  <h3 id="program-review-title" className="font-semibold">Ngành và chương trình đào tạo</h3>
                  {catalogError && <p role="alert" className="mt-2 text-sm text-red-700">{catalogError}</p>}
                  <div className="mt-3 grid gap-3 sm:grid-cols-2">
                    <label className="text-sm font-medium text-slate-700">
                      Ngành đào tạo
                      <select value={form.major_id} onChange={(event) => updateProgram("major_id", event.target.value)}
                        disabled={!editable || !!busy || !catalog.majors.length} className={inputClass}>
                        <option value="" disabled>Chọn ngành theo danh mục</option>
                        {catalog.majors.map((entry) => <option key={entry.id} value={entry.id}>{entry.name} · {entry.id}</option>)}
                      </select>
                      {Boolean(major?.properties.ten_nguon) && (
                        <span className="mt-1 block text-xs font-normal text-slate-500">PDF ghi {String(major?.properties.ten_nguon)}</span>
                      )}
                    </label>
                    <label className="text-sm font-medium text-slate-700">
                      Tên tiếng Anh
                      <input value={selectedMajor?.english_name ?? ""} readOnly className={inputClass} />
                    </label>
                    <label className="text-sm font-medium text-slate-700">
                      Đơn vị quản lý
                      <select value={form.unit_id} disabled={!editable || !!busy || !catalog.units.length}
                        onChange={(event) => updateProgram("unit_id", event.target.value)} className={inputClass}>
                        <option value="">Chưa xác định</option>
                        {managerId && !catalog.units.some((entry) => entry.id === managerId) && (
                          <option value={managerId} disabled>{String(manager?.properties.ten_nguon || manager?.text || managerId)} · cần đối chiếu</option>
                        )}
                        {catalog.units.map((entry) => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
                      </select>
                      {Boolean(manager?.properties.ten_nguon) && (
                        <span className="mt-1 block text-xs font-normal text-slate-500">PDF ghi {String(manager?.properties.ten_nguon)}</span>
                      )}
                    </label>
                    <label className="text-sm font-medium text-slate-700">
                      Loại hình
                      <select value={form.loai_hinh} disabled={!editable || !!busy}
                        onChange={(event) => updateProgram("loai_hinh", event.target.value)} className={inputClass}>
                        <option value="" disabled>Chọn loại hình</option>
                        <option>Đại trà</option>
                        <option>Chất lượng cao</option>
                      </select>
                    </label>
                    {programFields.map(([field, label, type, step]) => (
                      <label key={field} className="text-sm font-medium text-slate-700">
                        {label}
                        <input type={type} step={step} min={type === "number" ? 0 : undefined} value={form[field]}
                          readOnly={!editable} disabled={!!busy} onChange={(event) => updateProgram(field, event.target.value)} className={inputClass} />
                      </label>
                    ))}
                  </div>
                  {!!unmatchedUnits.length && (
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-950">
                      <p>Đơn vị khác trong PDF cần đối chiếu: {unmatchedUnits.map((node) => String(node.properties.ten_nguon || node.text)).join(", ")}</p>
                      {editable && catalog.units.some((unit) => unit.id === form.unit_id) && (
                        <button type="button" disabled={!!busy} onClick={() => {
                          setProgramEdits((previous) => ({ ...previous, unit_id: form.unit_id! }));
                          setFeedback(null);
                        }} className="rounded px-2 py-1 font-semibold text-blue-800 hover:bg-blue-100">
                          Dùng đơn vị theo danh mục
                        </button>
                      )}
                    </div>
                  )}
                  <dl className="mt-4 flex flex-wrap gap-x-6 gap-y-2 border-t border-slate-100 pt-3 text-xs">
                    <div className="flex items-center gap-2"><dt className="text-slate-600">Mã ngành</dt><dd className="font-mono font-semibold">{form.major_id || "—"}</dd></div>
                    <div className="flex items-center gap-2"><dt className="text-slate-600">Mã chương trình</dt><dd className="font-mono font-semibold">{programId || "—"}</dd></div>
                  </dl>
                </section>

                <section aria-labelledby="course-list-title" className="space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <h3 id="course-list-title" className="font-semibold">Học phần</h3>
                    {editable && (
                      <button type="button" disabled={!!busy} onClick={() => setAddCourse({ warning: null })}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-blue-200 px-3 py-1.5 text-sm font-semibold text-blue-800 hover:bg-blue-50 disabled:opacity-50">
                        <Plus aria-hidden="true" size={16} /> Thêm học phần
                      </button>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-3">
                    <input type="search" aria-label="Tìm học phần" value={filter} onChange={(event) => setFilter(event.target.value)}
                      placeholder="Tìm mã hoặc tên học phần" className="min-w-44 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm" />
                    <label className="flex items-center gap-2 text-sm text-slate-700">
                      <input type="checkbox" checked={problemOnly} onChange={(event) => setProblemOnly(event.target.checked)} />
                      Cần rà soát
                    </label>
                  </div>
                  <p className="text-xs tabular-nums text-slate-600">{displayedCourses.length} / {courseNodes.length} học phần</p>
                  <div className="overflow-x-auto rounded-lg border border-slate-200">
                    <table className="w-full text-left text-sm">
                      <thead className="bg-slate-50 text-xs text-slate-700">
                        <tr>
                          {["Mã HP", "Tên học phần", "Tín chỉ", "Tiết LT", "Tiết TH", "Nguồn"].map((title) => (
                            <th scope="col" key={title} className="whitespace-nowrap px-3 py-2">{title}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {displayedCourses.map((node) => {
                          const sourcePage = Number(node.properties.trang_nguon);
                          return (
                            <tr key={node.id} className="cursor-pointer hover:bg-blue-50/60" onClick={() => setSelectedCourse(node.id)}>
                              <th scope="row" className="px-3 py-2 text-xs text-slate-700">{node.id}</th>
                              <td className="px-3 py-2">
                                <button type="button" onClick={(event) => { event.stopPropagation(); setSelectedCourse(node.id); }}
                                  className="text-left font-medium text-blue-800 hover:underline">
                                  {courseValue(node, "ten_hp") || "Mở chi tiết học phần"}
                                </button>
                                {groupsByCourse.has(node.id) && (
                                  <p className="mt-0.5 text-xs text-slate-500">{groupsByCourse.get(node.id)?.join(" · ")}</p>
                                )}
                              </td>
                              {(["so_tin_chi", "so_tiet_ly_thuyet", "so_tiet_thuc_hanh"] as const).map((field) => (
                                <td key={field} className="px-3 py-2 tabular-nums">{courseValue(node, field)}</td>
                              ))}
                              <td className="px-3 py-2 text-xs text-slate-600">
                                <p>{draftByCode.has(node.id) ? "Thêm tay · chưa lưu" : sourceLabels[node.extracted_by] ?? node.extracted_by}</p>
                                {draftByCode.has(node.id) && (
                                  <button type="button" disabled={!!busy} onClick={(event) => {
                                    event.stopPropagation();
                                    setNewCourses((previous) => previous.filter((item) => item.ma_hp !== node.id));
                                    setCourseEdits((previous) => {
                                      const next = { ...previous };
                                      delete next[node.id];
                                      return next;
                                    });
                                  }} className="block whitespace-nowrap text-red-700 hover:underline disabled:opacity-50">
                                    Bỏ bản nháp
                                  </button>
                                )}
                                {pdfUrl && sourcePage > 0 && (
                                  <button type="button" onClick={(event) => { event.stopPropagation(); jump(sourcePage); }}
                                    className="whitespace-nowrap text-blue-700 hover:underline">Trang {sourcePage}</button>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                    {!displayedCourses.length && <p className="p-4 text-sm text-slate-600">{courseNodes.length ? "Không có học phần phù hợp." : "Chưa có học phần."}</p>}
                  </div>
                </section>
              </>
            )}
            {payload && !isCurriculum && (
              <section aria-label="Nội dung tài liệu" className="space-y-3">
                {payload.nodes.map((node) => (
                  <details key={node.id} className="rounded-lg border border-slate-200 p-3">
                    <summary className="cursor-pointer text-sm font-semibold">{node.label} · {node.id}</summary>
                    <label className="mt-3 block text-sm font-medium text-slate-700">
                      Nội dung
                      <textarea rows={5} value={textEdits[node.id] ?? node.text} readOnly={!editable} disabled={!!busy}
                        onChange={(event) => {
                          const value = event.target.value;
                          setTextEdits((previous) => {
                            const next = { ...previous, [node.id]: value };
                            if (value === node.text) delete next[node.id];
                            return next;
                          });
                          setFeedback(null);
                        }} className={inputClass + " resize-y"} />
                    </label>
                  </details>
                ))}
              </section>
            )}
          </div>}
        </div>

        {!target.pdfOnly && <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-200 bg-white px-4 py-3 sm:px-6">
          <p role={feedback?.error ? "alert" : "status"} className={"text-sm " + (feedback?.error ? "text-red-700" : "text-slate-600")}>
            {feedback?.message ?? (dirty ? "Có chỉnh sửa chưa lưu." : "")}
          </p>
          {editable && (
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <button type="button" onClick={save} disabled={!dirty || !payload || !!busy}
                className="rounded-lg border border-slate-300 px-3 py-2 text-sm font-semibold hover:bg-slate-50 disabled:opacity-50">
                {busy === "save" ? "Đang lưu…" : "Lưu chỉnh sửa"}
              </button>
              <button type="button" onClick={commit} disabled={dirty || !payload || !!busy}
                className="inline-flex items-center gap-2 rounded-lg bg-emerald-700 px-3 py-2 text-sm font-semibold text-white hover:bg-emerald-800 disabled:opacity-50">
                <CheckCircle2 size={16} /> {busy === "commit" ? "Đang nạp…" : "Duyệt và nạp Neo4j"}
              </button>
            </div>
          )}
        </footer>}
        {course && payload && (
          <CourseDetails key={course.id} course={course} groups={groupsByCourse.get(course.id) ?? []}
            edges={payload.edges} changes={courseEdits[course.id] ?? {}} editable={editable && !busy}
            onChange={(field, value) => updateCourse(course, field, value)}
            onClose={() => setSelectedCourse("")} onJump={pdfUrl ? jump : undefined} />
        )}
        {addCourse && (
          <AddCourseDialog warning={addCourse.warning} groups={groupOptions} codes={new Set(courseNodes.map((node) => node.id))}
            onClose={() => setAddCourse(null)} onAdd={(item) => {
              setNewCourses((previous) => [...previous, item]);
              setAddCourse(null);
              setProblemOnly(false);
              setFilter("");
              setFeedback(null);
            }} />
        )}
      </section>
    </dialog>
  );
}
