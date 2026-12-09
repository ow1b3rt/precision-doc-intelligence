export const API = "/api/v1";

export function csrf() {
  return document.cookie.split("; ").find(value => value.startsWith("ndi_csrf="))?.slice(9) ?? "";
}

export async function request<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(API + path, {
    method, credentials: "same-origin", cache: "no-store",
    headers: method === "GET" ? {} : { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    throw new Error(typeof result.detail === "string" ? result.detail : "Request failed. Check the entered values.");
  }
  return response.status === 204 ? undefined as T : response.json();
}

export type UploadResult = { uploads: string[]; duplicates: { original_filename: string }[] };

export function upload<T = UploadResult>(path: string, body: FormData, progress: (value: number) => void) {
  return new Promise<T>((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", API + path);
    xhr.setRequestHeader("X-CSRF-Token", csrf());
    xhr.upload.onprogress = event => { if (event.lengthComputable) progress(event.loaded / event.total); };
    xhr.onerror = () => reject(new Error("Upload connection interrupted."));
    xhr.onload = () => {
      let result;
      try { result = JSON.parse(xhr.responseText); } catch { reject(new Error("Unable to upload files.")); return; }
      if (xhr.status >= 200 && xhr.status < 300) resolve(result);
      else reject(new Error(typeof result.detail === "string" ? result.detail : "Unable to upload files."));
    };
    xhr.send(body);
  });
}

export const displayDate = (value: string) =>
  new Intl.DateTimeFormat("en", { dateStyle: "medium", timeStyle: "short",
    timeZone: process.env.NEXT_PUBLIC_DISPLAY_TIMEZONE || "Asia/Kathmandu" }).format(new Date(value));

export type Role = "admin" | "consultancy" | "translator" | "reviewer" | "student";
export type Account = { id: string; username: string; role: Role; display_name: string; is_active: boolean };
export type Consultancy = { id: string; display_name: string; is_active: boolean; student_count: number };
export type Person = { id: string; full_name: string; reference_code: string; notes?: string; created_at: string; updated_at?: string; archived_at?: string;
  managed?: boolean; consultancy_id?: string | null; translator_id?: string | null; student_account?: Pick<Account, "id" | "username" | "is_active"> | null };
export type SourcePage = [string, number];
export type DocumentRow = { id: string; title: string; document_type: string; grouping_status: string; revision: number; pages: SourcePage[]; latest?: Version; processing?: string; archived_at?: string; created_at?: string;
  workflow_status?: string | null; reviewer_id?: string | null; translation_preferences?: { auto: boolean; verify: boolean } | null };
export type Original = { id: string; original_filename: string; page_count: number };
export type Job = { id: string; person_id: string; document_id?: string; job_type: string; current_stage: string; status: string; attempt_count: number; created_at: string; can_manage?: boolean };
export type Notice = { id: string; job_id: string; title: string; read_at?: string; created_at: string };
export type Version = { id: string; version: number; source_revision: number; correction_base_id?: string | null; review_status: string; review_notes: string; has_preview: boolean; preview_pending?: boolean; reviewer_assigned?: boolean; verification_method?: "full" | "targeted" | "field_checks" | null; layout_template_id?: string | null; layout_status?: "APPLIED" | "NEEDS_REVIEW" | null; layout_candidate_status?: "CANDIDATE" | "APPROVED" | null; layout_version?: number | null; profile_status?: "EXTRACTED" | "FALLBACK_QUEUED" | "UNAVAILABLE" | null; profile_conflicts?: number | null };
export type CorrectionReview = { base_version: number | null; changes: {
  fact_id: string; label: string; before: string; after: string; upload_id: string; page: number; confirmed: boolean;
}[] };
export type ProfileFact = { id: string; key: string; label: string; value: string; extracted_value: string;
  review_status: "PROPOSED" | "CONFIRMED" | "DISMISSED"; conflict: boolean;
  confirmed_from_translation_id?: string | null;
  source: { document_id: string; title: string; revision: number; upload_id: string; page: number; current_revision: number } };
export type Profile = { sections: { id: string; title: string; facts: ProfileFact[];
  confirmed: { label: string; value: string; conflict: boolean; evidence_count: number }[] }[];
  extractions: { document_id: string; revision: number; job_id: string; status: string }[] };
