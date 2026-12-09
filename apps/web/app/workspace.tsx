"use client";

import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from "@tanstack/react-query";
import { zodResolver } from "@hookform/resolvers/zod";
import { ArrowLeft, ArrowRight, Bell, Building2, ClipboardList, Columns2, FileStack, FolderOpen, LayoutDashboard, LogOut, Maximize, Menu, Plus, Settings as SettingsIcon, UploadCloud, UserRound, X } from "lucide-react";
import Link from "next/link";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, useSyncExternalStore, type FormEvent, type ReactNode } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { API, csrf, displayDate, request, upload, type Account, type Consultancy, type Role, type CorrectionReview, type DocumentRow, type Job, type Notice, type Original, type Person, type Profile, type ProfileFact, type SourcePage, type UploadResult, type Version } from "./client";
import { Pdf } from "./pdf";
import { Brand, Button, PageHeader, StatusBadge } from "./ui";

const WordEditor = dynamic(() => import("./word-editor").then(module => module.WordEditor), {
  ssr: false,
  loading: () => <p role="status">Opening editor…</p>,
});

const loginSchema = z.object({ username: z.string().min(1).max(80), password: z.string().min(1).max(256) });
const nameSchema = z.string().trim().min(1).max(160);
const label = (value: string) => value.replaceAll("_", " ").toLowerCase();
const groupingLabel = (value: string) => value === "REVIEW_REQUIRED" ? "Grouping Review Required" : label(value);
const verificationMethods = { full: "Full verification", targeted: "Targeted numeric verification", field_checks: "Printed numeric fields checked" };
const pendingTranslation = (value?: string) => ["QUEUED", "RUNNING", "RETRY_SCHEDULED", "CANCEL_REQUESTED"].includes(value ?? "");
const message = (error: unknown) => error instanceof Error ? error.message : "The request could not be completed.";

function useData<T>(path: string, refresh?: number, enabled = true) {
  return useQuery({ queryKey: [path], queryFn: () => request<T>(path), refetchInterval: refresh, enabled });
}

function State({ query, empty, emptyTitle = "Nothing to display yet", emptyDescription, children }: {
  query: { isPending: boolean; error: Error | null; refetch: () => unknown };
  empty?: boolean; emptyTitle?: string; emptyDescription?: string; children: ReactNode;
}) {
  if (query.isPending) return <p role="status" className="panel loading-state">Loading…</p>;
  if (query.error) return <div className="panel stack"><p role="alert" className="error">{query.error.message}</p><div><Button onClick={() => void query.refetch()}>Retry</Button></div></div>;
  if (empty) return <div className="panel empty-state">
    <FolderOpen size={22} aria-hidden="true" /><strong>{emptyTitle}</strong>
    {emptyDescription && <p className="muted">{emptyDescription}</p>}
  </div>;
  return children;
}

function useAction() {
  const cache = useQueryClient();
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function run<T>(action: () => Promise<T>, success: string | ((result: T) => string)) {
    setBusy(true); setError(""); setFeedback("");
    try { const result = await action(); await cache.invalidateQueries(); setFeedback(typeof success === "string" ? success : success(result)); }
    catch (cause) { setError(message(cause)); }
    finally { setBusy(false); }
  }
  return { run, busy, status: <>{error && <p className="error" role="alert">{error}</p>}{feedback && <p className="success" role="status">{feedback}</p>}</> };
}

function Login() {
  const router = useRouter();
  const form = useForm<z.infer<typeof loginSchema>>({ resolver: zodResolver(loginSchema) });
  const [error, setError] = useState("");
  const [visible, setVisible] = useState(false);
  return <main className="login">
    <div className="login-brand">
      <Brand />
      <div className="document-art" aria-hidden="true">
        <div className="art-sheet art-sheet-back" />
        <div className="art-sheet art-sheet-front"><FileStack size={42} strokeWidth={1.4} /><i /><i /><i /><i /></div>
      </div>
    </div>
    <section className="login-content"><div className="login-form stack">
    <PageHeader title="Sign in" description="Access your private document workspace." />
    <form className="stack" onSubmit={form.handleSubmit(async values => {
      setError("");
      try { await request("/auth/login", "POST", values); router.replace("/"); router.refresh(); }
      catch (cause) { setError(message(cause)); }
    })}>
      <label>Username<input autoComplete="username" required {...form.register("username")} /></label>
      <div className="password-field">
        <label htmlFor="password">Password</label>
        <Button type="button" variant="ghost" onClick={() => setVisible(!visible)}>{visible ? "Hide password" : "Show password"}</Button>
        <input id="password" type={visible ? "text" : "password"} autoComplete="current-password" required {...form.register("password")} />
      </div>
      {(error || Object.keys(form.formState.errors).length > 0) && <p role="alert" className="error">{error || "Enter a valid username and password."}</p>}
      <Button variant="primary" disabled={form.formState.isSubmitting}>{form.formState.isSubmitting ? "Signing in…" : "Sign in"}<ArrowRight size={17} aria-hidden="true" /></Button>
    </form>
  </div></section></main>;
}

function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => { dialog.current?.showModal(); }, []);
  function dismiss() {
    dialog.current?.close();
    close();
  }
  return <dialog ref={dialog} aria-label={title} onCancel={event => { event.preventDefault(); dismiss(); }}>
    <header className="dialog-heading row between"><h2>{title}</h2><Button variant="ghost" aria-label="Close" onClick={dismiss}><X size={18} /></Button></header>
    <div className="dialog-content stack">{children}</div>
  </dialog>;
}

type DashboardStats = {
  people: number; documents: number; queued: number; running: number; translations: number;
  failed: number; awaiting_review: number; input_tokens: number; output_tokens: number;
};

const formatCount = (count?: number) => count?.toLocaleString() ?? "—";

function DashboardOverview({ stats }: { stats: DashboardStats }) {
  return <div className="metrics" aria-label="Workspace totals">
    {([
      ["Students", stats.people, UserRound],
      ["Documents", stats.documents, FileStack],
      ["Translation versions", stats.translations, Columns2],
      ["Grouping reviews", stats.awaiting_review, ClipboardList],
    ] as const).map(([name, count, Icon]) => <div key={name} className="panel metric">
      <Icon size={19} aria-hidden="true" /><div><p className="metric-count">{formatCount(count)}</p><p className="muted">{name}</p></div>
    </div>)}
  </div>;
}

function DashboardActivity({ stats }: { stats: DashboardStats }) {
  const { queued, running, failed, input_tokens, output_tokens } = stats;
  return <div className="stack dashboard-side">
    <section className="panel stack dashboard-detail">
      <div className="row between"><h2>Processing</h2><Link className="text-link" href="/queue">View queue <ArrowRight size={15} aria-hidden="true" /></Link></div>
      <dl>{([["Queued", queued], ["Running", running], ["Failed", failed]] as const).map(([name, count]) =>
        <div className="row between" key={name}><dt>{name}</dt><dd>{formatCount(count)}</dd></div>)}</dl>
    </section>
    <section className="panel stack dashboard-detail">
      <div className="row between"><h2>Token usage</h2><Link className="text-link" href="/usage">View usage <ArrowRight size={15} aria-hidden="true" /></Link></div>
      <dl>{([["Input", input_tokens], ["Output", output_tokens]] as const).map(([name, count]) =>
        <div className="row between" key={name}><dt>{name}</dt><dd>{formatCount(count)}</dd></div>)}</dl>
    </section>
  </div>;
}

function Consultancies() {
  const [search, setSearch] = useState("");
  const [offset, setOffset] = useState(0);
  const consultancies = useData<Consultancy[]>("/consultancies?" + new URLSearchParams({ search, offset: String(offset) }));
  return <div className="stack page-stack">
    <PageHeader title="Consultancies" description="Browse students by consultancy." />
    <div className="panel filters">
      <label className="search-field">Search consultancies<input value={search} maxLength={160}
        onChange={event => { setSearch(event.target.value); setOffset(0); }} /></label>
    </div>
    <State query={consultancies} empty={!consultancies.data?.length} emptyTitle="No matching consultancies">
      <div className="panel people-list"><ul>
        {consultancies.data?.map(consultancy => <li key={consultancy.id}>
          <Link className="person-link" href={`/consultancies/${consultancy.id}`}>
            <span className="person-icon"><Building2 size={19} aria-hidden="true" /></span>
            <span className="person-details"><strong>{consultancy.display_name}</strong>
              <span className="muted">{consultancy.student_count} {consultancy.student_count === 1 ? "student" : "students"}</span></span>
            {!consultancy.is_active && <StatusBadge value="archived">Disabled</StatusBadge>}
            <ArrowRight className="person-arrow" size={17} aria-hidden="true" />
          </Link>
        </li>)}
      </ul></div>
    </State>
    {(offset > 0 || consultancies.data?.length === 100) && <div className="row">
      <Button disabled={offset === 0} onClick={() => setOffset(offset - 100)}>Previous page</Button>
      <Button disabled={consultancies.data?.length !== 100} onClick={() => setOffset(offset + 100)}>Next page</Button>
    </div>}
  </div>;
}

function Students({ dashboard, role, consultancyId }: { dashboard: boolean; role: Role; consultancyId?: string }) {
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState("recent");
  const [archived, setArchived] = useState("");
  const [assignment, setAssignment] = useState("");
  const [offset, setOffset] = useState(0);
  const filters = new URLSearchParams({ search, sort, offset: String(offset) });
  if (archived) filters.set("archived", archived);
  if (assignment) filters.set("assignment", assignment);
  if (consultancyId) filters.set("consultancy_id", consultancyId);
  const consultancy = useData<Consultancy>(`/consultancies/${consultancyId}`, undefined, !!consultancyId);
  const people = useData<Person[]>("/students?" + filters);
  const stats = useData<DashboardStats>("/dashboard", 4500, dashboard);
  const action = useAction();
  const router = useRouter();
  const [creating, setCreating] = useState(false);
  const filtered = !!(search || archived || assignment);
  const canCreate = !consultancyId && (role === "admin" || role === "consultancy");
  if (consultancyId && !consultancy.data) {
    return <State query={consultancy}>{null}</State>;
  }
  return <div className="stack page-stack">
    {consultancyId && <Link className="text-link back-link" href="/consultancies"><ArrowLeft size={15} aria-hidden="true" /> Consultancies</Link>}
    <PageHeader title={dashboard ? "Dashboard" : consultancy.data?.display_name ?? "Students"}
      description={dashboard ? "At a glance across your document workspaces." : consultancyId ? "Student workspaces at this consultancy." : "Find and manage individual document workspaces."}>
      {canCreate && <Button variant="primary" onClick={() => setCreating(true)}><Plus size={18} aria-hidden="true" /> New student</Button>}
    </PageHeader>
    {dashboard && <State query={stats}>{stats.data && <DashboardOverview stats={stats.data} />}</State>}
    {!dashboard && <div className="panel filters" role="group" aria-label="Student filters">
      <label className="search-field">Search students<input placeholder="Search by name or reference" value={search} onChange={event => { setSearch(event.target.value); setOffset(0); }} maxLength={160} /></label>
      <label>Sort<select value={sort} onChange={event => { setSort(event.target.value); setOffset(0); }}>
        <option value="recent">Recently updated</option><option value="name">Name</option></select></label>
      <label>Workspace status<select value={archived} onChange={event => { setArchived(event.target.value); setOffset(0); }}>
        <option value="">All workspaces</option><option value="false">Active</option><option value="true">Archived</option></select></label>
      {role === "admin" && <label>Assignment<select value={assignment} onChange={event => { setAssignment(event.target.value); setOffset(0); }}>
        <option value="">All assignments</option><option value="translator">Awaiting translator</option><option value="reviewer">Awaiting reviewer</option>
      </select></label>}
    </div>}
    <div className={dashboard ? "dashboard-grid" : undefined}>
      <section className="stack directory" aria-label={dashboard ? "Recent students" : "Student directory"}>
        {dashboard && <div className="row between"><h2>Recent students</h2><Link className="text-link" href="/students">View all students <ArrowRight size={15} aria-hidden="true" /></Link></div>}
        <State query={people} empty={!people.data?.length}
          emptyTitle={filtered ? "No matching students" : "No students yet"}
          emptyDescription={filtered ? "Try a different search or filter." : consultancyId ? undefined : canCreate ? "Create a student to start organizing their documents." : "Assigned students will appear here."}>
          <div className="panel people-list"><ul>
            {people.data?.slice(0, dashboard ? 5 : 100).map(person => <li key={person.id}>
              <Link className="person-link" href={`/students/${person.id}`}>
                <span className="person-icon"><UserRound size={19} aria-hidden="true" /></span>
                <span className="person-details"><strong>{person.full_name}</strong>
                  <span className="muted">{[person.reference_code, `Updated ${displayDate(person.updated_at ?? person.created_at)}`].filter(Boolean).join(" · ")}</span></span>
                <StatusBadge value={person.archived_at ? "archived" : "active"}>{person.archived_at ? "Archived" : "Active"}</StatusBadge>
                <ArrowRight className="person-arrow" size={17} aria-hidden="true" />
              </Link>
            </li>)}
          </ul></div>
        </State>
      </section>
      {dashboard && stats.data && <DashboardActivity stats={stats.data} />}
    </div>
    {!dashboard && (offset > 0 || people.data?.length === 100) && <div className="row"><Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 100))}>Previous page</Button>
      <Button disabled={people.data?.length !== 100} onClick={() => setOffset(offset + 100)}>Next page</Button></div>}
    {creating && <Modal title="New student" close={() => setCreating(false)}>
      <form className="stack" onSubmit={event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        void action.run(async () => {
          const person = await request<Person>("/students", "POST", {
            full_name: nameSchema.parse(form.get("name")), reference_code: form.get("reference"), notes: form.get("notes"),
            account: { username: form.get("username"), password: form.get("password") },
            consultancy_id: form.get("assignee") || null,
          });
          router.push(`/students/${person.id}`);
        }, "Workspace created.");
      }}>
        <label>Full name<input name="name" required maxLength={160} /></label>
        <label>Reference code<input name="reference" maxLength={80} /></label>
        <label>Notes<textarea name="notes" maxLength={4000} /></label>
        {role === "admin" && <AccountSelect role="consultancy" optionalLabel="No consultancy" />}
        <LoginFields />
        {action.status}<Button variant="primary" disabled={action.busy}>Create student</Button>
      </form>
    </Modal>}
  </div>;
}

function LoginFields() {
  return <>
    <label>Username<input name="username" required maxLength={80} pattern="[a-zA-Z0-9_.\-]+" autoComplete="off" /></label>
    <label>Initial password<input name="password" type="password" minLength={12} maxLength={256} required autoComplete="new-password" /></label>
  </>;
}

function AccountSelect({ role, current, optionalLabel }: { role: Role; current?: string | null; optionalLabel: string }) {
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState(current ?? "");
  const query = useData<Account[]>("/accounts?" + new URLSearchParams({ role, active: "true", search }));
  return <>
    <label>Find {role}<input value={search} onChange={event => setSearch(event.target.value)} maxLength={160} /></label>
    <label>{role[0].toUpperCase() + role.slice(1)}<select name="assignee" value={selected} onChange={event => setSelected(event.target.value)}>
      <option value="">{optionalLabel}</option>
      {selected && !query.data?.some(row => row.id === selected) && <option value={selected}>{selected === current ? "Current assignment" : "Selected account"}</option>}
      {query.data?.map(row => <option key={row.id} value={row.id}>{row.display_name} ({row.username})</option>)}
    </select></label>
    {query.error && <p role="alert" className="error">{query.error.message}</p>}
  </>;
}

function AssignmentModal({ path, role, current, close }: { path: string; role: "translator" | "reviewer"; current?: string | null; close: () => void }) {
  const action = useAction();
  return <Modal title={`Assign ${role}`} close={close}>
    <form className="stack" onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      void action.run(async () => {
        await request(path, "PATCH", { assignee_id: data.get("assignee") || null });
        close();
      }, "Assignment saved.");
    }}>
      <AccountSelect role={role} current={current} optionalLabel="Unassigned" />
      {action.status}<Button variant="primary" disabled={action.busy}>Save assignment</Button>
    </form>
  </Modal>;
}

function AccountModal({ account, close }: { account?: Pick<Account, "id" | "username" | "is_active">; close: () => void }) {
  const action = useAction();
  return <Modal title={account ? `Manage ${account.username}` : "New staff account"} close={close}>
    <form className="stack" onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      void action.run(async () => {
        if (account) await request(`/accounts/${account.id}`, "PATCH", {
          password: data.get("password") || null, active: data.has("active"),
        });
        else await request("/accounts", "POST", {
          display_name: data.get("name"), username: data.get("username"), password: data.get("password"), role: data.get("role"),
        });
        close();
      }, "Account saved.");
    }}>
      {account ? <>
        <label>New password<input name="password" type="password" minLength={12} maxLength={256} autoComplete="new-password" /></label>
        <label className="row"><input type="checkbox" name="active" defaultChecked={account.is_active} /> Account active</label>
      </> : <>
        <label>Display name<input name="name" required maxLength={160} /></label>
        <label>Role<select name="role"><option value="consultancy">Consultancy</option><option value="translator">Translator</option><option value="reviewer">Reviewer</option></select></label>
        <LoginFields />
      </>}
      {action.status}<Button variant="primary" disabled={action.busy}>{account ? "Save account" : "Create account"}</Button>
    </form>
  </Modal>;
}

function AccountsPage({ username }: { username: string }) {
  const [search, setSearch] = useState("");
  const [role, setRole] = useState("");
  const [offset, setOffset] = useState(0);
  const [editing, setEditing] = useState<Account | null>();
  const filters = new URLSearchParams({ search, offset: String(offset) });
  if (role) filters.set("role", role);
  const accounts = useData<Account[]>("/accounts?" + filters);
  return <div className="stack page-stack">
    <PageHeader title="Accounts" description="Create staff accounts and manage account access.">
      <Button variant="primary" onClick={() => setEditing(null)}><Plus size={18} aria-hidden="true" /> New staff account</Button>
    </PageHeader>
    <div className="panel filters" role="group" aria-label="Account filters">
      <label className="search-field">Search accounts<input value={search} onChange={event => { setSearch(event.target.value); setOffset(0); }} maxLength={160} /></label>
      <label>Role<select value={role} onChange={event => { setRole(event.target.value); setOffset(0); }}>
        <option value="">All roles</option><option value="admin">Admin</option><option value="consultancy">Consultancy</option><option value="translator">Translator</option><option value="reviewer">Reviewer</option><option value="student">Student</option>
      </select></label>
    </div>
    <State query={accounts} empty={!accounts.data?.length} emptyTitle="No matching accounts">
      <div className="panel record-list">{accounts.data?.map(account => <div className="row between record-row" key={account.id}>
        <div><strong>{account.display_name}</strong><p className="muted">{account.username} · {account.role}</p></div>
        <div className="row"><StatusBadge value={account.is_active ? "active" : "archived"}>{account.is_active ? "Active" : "Disabled"}</StatusBadge>
          {account.username !== username && <Button aria-label={`Manage ${account.username}`} onClick={() => setEditing(account)}>Manage</Button>}</div>
      </div>)}</div>
    </State>
    {(offset > 0 || accounts.data?.length === 100) && <div className="row">
      <Button disabled={!offset} onClick={() => setOffset(offset - 100)}>Previous page</Button>
      <Button disabled={accounts.data?.length !== 100} onClick={() => setOffset(offset + 100)}>Next page</Button>
    </div>}
    {editing !== undefined && <AccountModal account={editing ?? undefined} close={() => setEditing(undefined)} />}
  </div>;
}

function UploadModal({ id, close, automation = false }: { id: string; close: () => void; automation?: boolean }) {
  const action = useAction();
  const settings = useData<{ verification_default: boolean }>("/settings", undefined, automation);
  const [files, setFiles] = useState<File[]>([]);
  const [progress, setProgress] = useState<Record<number, number>>({});
  const [duplicates, setDuplicates] = useState("");
  const saved = useRef(new Map<File, UploadResult>());
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const options = new FormData(event.currentTarget);
    void action.run(async () => {
      const accepted = new Set<string>();
      const skipped = [];
      for (const [index, file] of files.entries()) {
        let result = saved.current.get(file);
        if (!result) {
          const data = new FormData();
          data.append("files", file);
          data.set("defer", "true");
          data.set("reprocess", String(options.has("reprocess")));
          try {
            result = await upload<UploadResult>(`/students/${id}/uploads`, data, value => setProgress(previous => ({ ...previous, [index]: value })));
          } catch (cause) {
            throw new Error(`${file.name}: ${message(cause)}`);
          }
          saved.current.set(file, result);
        }
        for (const identifier of result.uploads) accepted.add(identifier);
        skipped.push(...result.duplicates.map(item => item.original_filename));
      }
      if (accepted.size) await request(`/students/${id}/identify`, "POST", {
        uploads: [...accepted], single: options.has("single"), auto: options.has("auto"), verify: options.has("verify"),
      });
      setDuplicates(skipped.join(", "));
      setFiles([]);
      setProgress({});
    }, "Upload processed. New files are queued for identification.");
  }
  return <Modal title="Upload documents" close={close}><form className="stack" onSubmit={submit}>
    <label className="dropzone" onDragOver={event => event.preventDefault()} onDrop={event => {
      event.preventDefault(); if (!action.busy) setFiles(previous => [...previous, ...Array.from(event.dataTransfer.files)].slice(0, 10));
    }}><UploadCloud size={25} aria-hidden="true" /><strong>Drop files here or select files</strong>
      <span className="muted">PDF or image files · Up to 10 at a time</span>
      <input name="local" type="file" multiple disabled={action.busy} accept=".pdf,.jpg,.jpeg,.png,.webp,.tif,.tiff"
      onChange={event => setFiles(previous => [...previous, ...Array.from(event.target.files ?? [])].slice(0, 10))} /></label>
    {files.map((file, index) => <div className="file-row row between" key={`${file.name}-${index}`}>
      <span>{file.name}</span>
      {progress[index] !== undefined && <progress aria-label={`Upload progress for ${file.name}`} value={progress[index]} max={1} />}
      <Button type="button" disabled={action.busy} onClick={() => {
        setFiles(files.filter((_, i) => i !== index)); setProgress({});
      }}>Remove</Button>
    </div>)}
    <label className="row"><input name="single" type="checkbox" /> Group all files as one document</label>
    {automation && <><label className="row"><input name="auto" type="checkbox" defaultChecked /> Automatically translate confirmed groups</label>
    <label className="row"><input name="verify" type="checkbox" key={String(settings.data?.verification_default)}
      defaultChecked={settings.data?.verification_default ?? false} /> Verify translations</label></>}
    <label className="row"><input name="reprocess" type="checkbox" /> Reprocess files already in this workspace</label>
    {duplicates && <p>Already uploaded: {duplicates}</p>}{action.status}
    <Button variant="primary" aria-busy={action.busy} disabled={!files.length || action.busy}>{action.busy ? "Uploading…" : files.length ? `Upload ${files.length} files` : "Upload files"}</Button>
  </form></Modal>;
}

function GroupModal({ person, originals, documents, close }: { person: string; originals: Original[]; documents: DocumentRow[]; close: () => void }) {
  type Group = { title: string; document_type: string; pages: SourcePage[] };
  const action = useAction();
  const [existing] = useState(documents);
  const [replaces, setReplaces] = useState<string[]>([]);
  const [groups, setGroups] = useState<Group[]>([{ title: "", document_type: "unknown", pages: [] }]);
  const [active, setActive] = useState(0);
  const all = originals.flatMap(item => Array.from({ length: item.page_count }, (_, index) => ({ item, number: index + 1 })));
  const same = (left: SourcePage, right: SourcePage) => left[0] === right[0] && left[1] === right[1];
  function change(index: number, patch: Partial<Group>) {
    setGroups(groups.map((group, i) => i === index ? { ...group, ...patch } : group));
  }
  const canSave = !action.busy && groups.every(group => group.title.trim() && group.pages.length);
  async function save(translation: "auto" | "none") {
    const expected_revisions = Object.fromEntries(existing.filter(row => replaces.includes(row.id))
      .map(row => [row.id, row.revision]));
    await request(`/students/${person}/group`, "POST", { replaces, groups, translation, expected_revisions });
    close();
  }
  return <Modal title="Correct document grouping" close={close}><div className="stack">
    <fieldset><legend>Replace existing groups</legend>{existing.filter(doc => !doc.archived_at && doc.grouping_status !== "SUPERSEDED").map(doc =>
      <label className="row" key={doc.id}><input type="checkbox" checked={replaces.includes(doc.id)} onChange={event => {
        if (event.target.checked) {
          setReplaces([...replaces, doc.id]);
          if (groups.length === 1 && groups[0].pages.length === 0) setGroups([{ title: doc.title, document_type: doc.document_type, pages: doc.pages }]);
        } else setReplaces(replaces.filter(value => value !== doc.id));
      }} /> {doc.title}</label>)}</fieldset>
    <div className="row">
      <label>Destination group<select value={active} onChange={event => setActive(Number(event.target.value))}>
        {groups.map((group, index) => <option key={index} value={index}>{group.title || `Group ${index + 1}`}</option>)}
      </select></label>
      <Button onClick={() => { setGroups([...groups, { title: "", document_type: "unknown", pages: [] }]); setActive(groups.length); }}>Add group</Button>
      {groups.length > 1 && <Button onClick={() => { setGroups(groups.filter((_, index) => index !== active)); setActive(0); }}>Remove group</Button>}
    </div>
    <label>Document title<input value={groups[active].title} maxLength={160} onChange={event => change(active, { title: event.target.value })} /></label>
    <label>Document type<input value={groups[active].document_type} maxLength={80} onChange={event => change(active, { document_type: event.target.value })} /></label>
    <div className="group-pages">{all.map(({ item, number }) => {
      const page: SourcePage = [item.id, number];
      const assigned = groups.findIndex(group => group.pages.some(value => same(value, page)));
      return <label key={`${item.id}-${number}`}><img className="thumb" alt={`${item.original_filename}, page ${number}`}
        src={`${API}/uploads/${item.id}/pages/${number}`} loading="lazy" />
        <span className="row"><input type="checkbox" checked={assigned === active} onChange={event => {
          const checked = event.target.checked;
          setGroups(groups.map((group, index) => ({ ...group, pages: [
            ...group.pages.filter(value => !same(value, page)), ...(checked && active === index ? [page] : []),
          ] })));
        }} /> Page {number}{assigned >= 0 ? ` · Group ${assigned + 1}` : ""}</span></label>;
    })}</div>
    <ol className="stack">{groups[active].pages.map((page, index, pages) => <li className="row" key={page.join("-")}>
      <span>{index + 1}. {originals.find(item => item.id === page[0])?.original_filename}, page {page[1]}</span>
      <Button aria-label={`Move page ${index + 1} up`} disabled={index === 0} onClick={() => {
        const swapped = [...pages]; [swapped[index - 1], swapped[index]] = [swapped[index], swapped[index - 1]]; change(active, { pages: swapped });
      }}>↑</Button>
      <Button aria-label={`Move page ${index + 1} down`} disabled={index === pages.length - 1} onClick={() => {
        const swapped = [...pages]; [swapped[index + 1], swapped[index]] = [swapped[index], swapped[index + 1]]; change(active, { pages: swapped });
      }}>↓</Button>
    </li>)}</ol>
    <p className="muted">Confirming queues translation for groups with automatic translation enabled.</p>
    {action.status}<div className="row">
      <Button variant="primary" disabled={!canSave} onClick={() => void action.run(() => save("auto"), "Grouping saved.")}>Confirm grouping</Button>
      <Button disabled={!canSave} onClick={() => void action.run(() => save("none"), "Grouping saved.")}>Confirm grouping only</Button>
    </div>
  </div></Modal>;
}

function InspectGrouping({ documents, originals, close, confirm, busy, status, automation }: {
  documents: DocumentRow[]; originals: Original[]; close: () => void;
  confirm: (translation: "always" | "none") => void; busy: boolean; status: ReactNode; automation: boolean;
}) {
  return <Modal title={documents.length === 1 ? "Inspect page grouping" : "Inspect selected page groups"} close={close}>
    {documents.map(row => <section key={row.id} className="stack">
      <h3>{row.title}</h3>
      <p className="muted">Verification {row.translation_preferences?.verify ? "enabled" : "disabled"}</p>
      <ol className="stack">{row.pages.map(([uploadId, number]) => {
        const name = originals.find(item => item.id === uploadId)?.original_filename ?? "Original";
        const source = `${API}/uploads/${uploadId}/pages/${number}`;
        return <li key={`${uploadId}-${number}`}>
          <a href={source} target="_blank" rel="noreferrer" className="row">
            <img className="thumb" src={source} alt="" loading="lazy" />{name}, page {number}
          </a>
        </li>;
      })}</ol>
    </section>)}
    {status}<div className="row">
      {automation && <Button variant="primary" disabled={busy} onClick={() => confirm("always")}>Confirm &amp; Translate</Button>}
      <Button variant={automation ? undefined : "primary"} disabled={busy} onClick={() => confirm("none")}>{automation ? "Confirm grouping only" : "Confirm grouping"}</Button>
    </div>
  </Modal>;
}

function Queue({ person, client = false }: { person?: string; client?: boolean }) {
  const [filter, setFilter] = useState("");
  const [kind, setKind] = useState("");
  const [_date, setDate] = useState("");
  const [selectedPerson, setSelectedPerson] = useState("");
  const people = useData<Person[]>("/students", undefined, !client);
  const search = new URLSearchParams();
  if (person || selectedPerson) search.set("person_id", person ?? selectedPerson);
  if (filter) search.set("status", filter);
  const query = useData<Job[]>("/jobs?" + search, 4000);
  const action = useAction();
  const rows = query.data?.filter(row => (!kind || row.job_type === kind) && (!_date || row.created_at.slice(0, 10) === _date));
  return <div className="stack"><div className="panel filters" role="group" aria-label="Job filters">
    {!person && <label>Student<select value={selectedPerson} onChange={event => setSelectedPerson(event.target.value)}>
      <option value="">All students</option>{people.data?.map(row => <option key={row.id} value={row.id}>{row.full_name}</option>)}
    </select></label>}
    <label>Status<select value={filter} onChange={event => setFilter(event.target.value)}>
      <option value="">All states</option>{["QUEUED", "RUNNING", "RETRY_SCHEDULED", "SUCCEEDED", "FAILED", "CANCEL_REQUESTED", "CANCELLED"].map(value => <option key={value} value={value}>{label(value)}</option>)}
    </select></label>
    <label>Job type<select value={kind} onChange={event => setKind(event.target.value)}>
      <option value="">All types</option>{(client ? ["segmentation", "export"] : ["segmentation", "translation", "profile", "preview", "export"]).map(value => <option key={value}>{value}</option>)}
    </select></label><label>Date<input type="date" value={_date} onChange={event => setDate(event.target.value)} /></label>
  </div>{action.status}
    <State query={query} empty={!rows?.length} emptyTitle="No matching jobs" emptyDescription="Jobs appear here when documents are processed or exports are requested.">
      <div className="panel table-wrap" tabIndex={0} role="region" aria-label="Processing jobs">
      <table><thead><tr><th>Job</th><th>Status</th><th>Stage</th><th>Attempts</th><th>Created</th><th>Actions</th></tr></thead>
        <tbody>{rows?.map(row => <tr key={row.id}><td>{client
          ? row.job_type === "segmentation" ? "Document identification" : "Download archive"
          : <Link href={`/students/${row.person_id}`}>{row.job_type}</Link>}
          <small className="muted">{people.data?.find(person => person.id === row.person_id)?.full_name}</small></td>
          <td><StatusBadge value={row.status}>{label(row.status)}</StatusBadge></td><td>{label(row.current_stage)}</td><td>{row.attempt_count}</td><td>{displayDate(row.created_at)}</td>
          <td><div className="row">{row.can_manage !== false && ["FAILED", "CANCELLED"].includes(row.status) && <Button disabled={action.busy}
            onClick={() => void action.run(() => request(`/jobs/${row.id}/retry`, "POST"), "Retry queued.")}>Retry</Button>}
            {row.can_manage !== false && ["RUNNING", "QUEUED", "RETRY_SCHEDULED"].includes(row.status) && <Button disabled={action.busy}
              onClick={() => void action.run(() => request(`/jobs/${row.id}/cancel`, "POST"), "Cancellation requested.")}>Cancel</Button>}
            {row.job_type === "export" && row.status === "SUCCEEDED" && <a href={`${API}/jobs/${row.id}/download`}>Download ZIP</a>}</div></td>
        </tr>)}</tbody>
      </table></div></State>
  </div>;
}

const compactReview = "(max-width: 900px)";

function subscribeToReviewWidth(change: () => void) {
  const media = window.matchMedia(compactReview);
  media.addEventListener("change", change);
  return () => media.removeEventListener("change", change);
}

type DraftPreview = { url: string; blob: Blob };

function ReviewScreen({ person, id, initialVersion = "", role }: { person: string; id: string; initialVersion?: string; role: Role }) {
  const versions = useData<Version[]>(`/documents/${id}/translations`, 5000);
  const [selected, setSelected] = useState(initialVersion);
  const version = versions.data?.find(row => row.id === selected) ?? versions.data?.[0];
  const workspace = useData<Person>(`/students/${person}`, undefined, role === "admin");
  const action = useAction();
  const legacy = role === "admin" && !!workspace.data && !workspace.data.managed;
  const isLatest = version?.id === versions.data?.[0]?.id;
  const mayEdit = legacy || ((role === "admin" || role === "translator") && versions.data?.[0]?.review_status !== "IN_REVIEW");
  const mayDecide = role === "admin" || (role === "reviewer" && version?.review_status === "IN_REVIEW");
  const waiting = version?.review_status === "IN_REVIEW" && version.reviewer_assigned === false;
  const maySubmit = (role === "translator" || (role === "admin" && !legacy)) && isLatest
    && (waiting || version?.review_status === "UNREVIEWED" || version?.review_status === "CORRECTION_REQUIRED");
  return <div className="stack page-stack document-review">
    <Link className="text-link back-link" href={`/students/${person}`}><ArrowLeft size={15} aria-hidden="true" /> Workspace</Link>
    <PageHeader title="Document review" description="Compare the source and translation, then record your review." />
    <State query={versions}>
      {version && <div className="panel review-toolbar">
        <label>Translation version<select value={version.id} onChange={event => setSelected(event.target.value)}>
          {versions.data?.map(row => <option key={row.id} value={row.id}>Version {row.version} · source revision {row.source_revision}</option>)}
        </select></label>{version.verification_method && <span>{verificationMethods[version.verification_method]}</span>}
        {version.layout_status && <span className="pill">{version.layout_status === "APPLIED" ? `Template v${version.layout_version} applied` : "Template layout needs review"}</span>}
        {version.layout_candidate_status && <span className="pill">Layout v{version.layout_version} {version.layout_candidate_status === "APPROVED" ? "ready for reuse" : "saved for review"}</span>}
        <StatusBadge value={version.review_status}>{workflowLabel(waiting ? "AWAITING_REVIEWER" : version.review_status)}</StatusBadge>
        {role !== "reviewer" && !!version.profile_conflicts && <Link href={`/students/${person}/knowledge-base`}>Review profile evidence</Link>}
        <div className="row review-actions">
          {mayEdit && <><Button asChild><Link href={`/students/${person}/review/${id}/highlights/${version.id}`}>Review highlights</Link></Button>
          <Button asChild><a href={`/students/${person}/review/${id}/edit/${version.id}`}>Full edit</a></Button></>}
          <Button asChild><a href={`${API}/translations/${version.id}/download`}>Download DOCX</a></Button>
          {maySubmit && <Button variant="primary" disabled={action.busy} onClick={() => void action.run(
            () => request<{ reviewer_assigned: boolean }>(`/translations/${version.id}/submit-review`, "POST"),
            result => result.reviewer_assigned ? "Submitted for review." : "Submitted. Waiting for an available reviewer.",
          )}>{waiting ? "Check reviewer assignment" : "Submit for review"}</Button>}
          {!legacy && mayDecide && isLatest && <Button asChild variant="primary"><a href="#review-decision">Record decision</a></Button>}
        </div>
      </div>}
      <ReviewPreviews documentId={id} version={version} />
      {action.status}
      {version?.review_notes && <section className="panel stack"><h2>Reviewer notes</h2><p>{version.review_notes}</p></section>}
      {role !== "reviewer" && version?.correction_base_id && <CorrectionPanel key={`corrections-${version.id}`} version={version} />}
      {version && mayDecide && (legacy || isLatest) && <form id="review-decision" key={`review-${version.id}`} className="panel stack" onSubmit={event => {
        event.preventDefault();
        const data = new FormData(event.currentTarget);
        void action.run(() => request(`/translations/${version.id}/review`, "POST", { status: data.get("status"), notes: data.get("notes") }), "Review saved.");
      }}><h2>Human review</h2>
        <label>Decision<select aria-label="Review status" name="status" required defaultValue={legacy ? version.review_status : ""}>
          {legacy ? ["UNREVIEWED", "IN_REVIEW", "APPROVED", "CORRECTION_REQUIRED"].map(value => <option key={value} value={value}>{label(value)}</option>)
            : <><option value="">Select a decision</option><option value="APPROVED">Approve translation</option><option value="CORRECTION_REQUIRED">Return for corrections</option></>}
        </select></label><label>Reviewer notes<textarea name="notes" defaultValue={version.review_notes} maxLength={4000} /></label>
        <div><Button variant="primary" disabled={action.busy}>Save review</Button></div>
      </form>}
      {mayEdit && <form key={`upload-${version?.id ?? "first"}`} className="panel stack" onSubmit={event => {
        event.preventDefault();
        const form = event.currentTarget;
        const data = new FormData(form);
        if (!data.get("base_version_id")) data.delete("base_version_id");
        void action.run(async () => {
          const corrected = await upload<{ id: string }>(`/documents/${id}/corrected-translation`, data, () => {});
          form.reset();
          setSelected(corrected.id);
        }, "Corrected version added.");
      }}><label>Corrected Word document<input name="file" type="file" accept=".docx" required /></label>
        {!!versions.data?.length && <label>Edited from<select name="base_version_id" defaultValue={version?.id ?? ""}>
          <option value="">Save without comparing</option>
          {versions.data.map(row => <option key={row.id} value={row.id}>Version {row.version} · source revision {row.source_revision}</option>)}
        </select></label>}
        <div><Button disabled={action.busy}>Add corrected version</Button></div></form>}
    </State>
  </div>;
}

function WordEditorScreen({ person, id, versionId }: { person: string; id: string; versionId: string }) {
  const versions = useData<Version[]>(`/documents/${id}/translations`);
  const review = `/students/${person}/review/${id}`;
  return <State query={versions}>
    {versions.data?.some(version => version.id === versionId)
      ? <WordEditor documentId={id} version={versionId} close={saved => window.location.assign(`${review}/${saved ?? versionId}`)} />
      : <div className="panel stack"><p>Translation version unavailable.</p><a href={review}>Back to review</a></div>}
  </State>;
}

function ReviewPreviews({ documentId, version, draft, translatedOnly = false }: {
  documentId: string;
  version?: Version;
  draft?: DraftPreview;
  translatedOnly?: boolean;
}) {
  const [view, setView] = useState<"compare" | "original" | "translation">();
  const compact = useSyncExternalStore(subscribeToReviewWidth, () => window.matchMedia(compactReview).matches, () => false);
  const activeView = translatedOnly ? "translation" : view ?? (compact ? "original" : "compare");
  const previewUrl = draft?.url || (version?.has_preview ? `${API}/translations/${version.id}/preview` : "");
  const action = useAction();
  return <div className="stack review-preview-panel">
    {!translatedOnly && <div className="row review-views" role="group" aria-label="Preview layout">
      <Button aria-pressed={activeView === "compare"} onClick={() => setView("compare")}><Columns2 size={17} aria-hidden="true" /> Compare</Button>
      <Button aria-pressed={activeView === "original"} onClick={() => setView("original")}><Maximize size={16} aria-hidden="true" /> Full-width original</Button>
      <Button aria-pressed={activeView === "translation"} onClick={() => setView("translation")}><Maximize size={16} aria-hidden="true" /> Full-width translation</Button>
    </div>}
    <div className="review-previews" data-view={activeView}>
      {!translatedOnly && <div className="panel review-pane review-original" hidden={activeView === "translation"}><h2>Original</h2>
        <Pdf key={version?.id ?? documentId} url={version ? `${API}/translations/${version.id}/source` : `${API}/documents/${documentId}/preview`} label="Original document" /></div>}
      <div className="panel review-pane review-translation" hidden={activeView === "original"}><h2>Translation</h2>
        {version && previewUrl ? <Pdf key={version.id} url={previewUrl} blob={draft?.blob} label="Translated document" />
          : <div className="preview-empty stack">
            {version?.preview_pending ? <p role="status" className="muted">Generating PDF preview…</p>
              : <p className="muted">{version ? "The PDF preview is unavailable. You can still download the DOCX." : "A translation will appear here after processing."}</p>}
            {version && !version.preview_pending && <div><Button disabled={action.busy} onClick={() => void action.run(() =>
              request(`/translations/${version.id}/preview`, "POST"), "Preview queued.")}>Retry preview</Button></div>}
          </div>}
      </div>
    </div>
    {action.status}
  </div>;
}

function HighlightReviewScreen({ person, id, versionId }: { person: string; id: string; versionId: string }) {
  const router = useRouter();
  const versions = useData<Version[]>(`/documents/${id}/translations`, 5000);
  const [draft, setDraft] = useState<DraftPreview>();
  const [saved, setSaved] = useState<Version>();
  const version = versions.data?.find(row => row.id === versionId) ?? (saved?.id === versionId ? saved : undefined);
  const review = `/students/${person}/review/${id}`;
  return <div className="stack page-stack document-review">
    <Link className="text-link back-link" href={`${review}/${versionId}`}><ArrowLeft size={15} aria-hidden="true" /> Document review</Link>
    <PageHeader title="Review highlights">{version && <span className="pill">Version {version.version}</span>}</PageHeader>
    <State query={versions}>
      {version ? <div className="highlight-workbench">
        <HighlightReview key={version.id} version={version} onPreview={setDraft}
          onSave={result => {
            setDraft(undefined);
            setSaved({ ...version, ...result, has_preview: false, preview_pending: true, correction_base_id: version.id,
              verification_method: null, review_status: "UNREVIEWED", review_notes: "" });
            router.replace(`${review}/highlights/${result.id}`, { scroll: false });
          }} />
        <ReviewPreviews documentId={id} version={version} draft={draft} translatedOnly />
      </div> : <p className="panel muted">Translation version unavailable.</p>}
    </State>
  </div>;
}

type Mark = { id: number; text: string; context: string };
type MarkEdit = { id: number; text: string; confirmed: boolean };

function HighlightReview({ version, onPreview, onSave }: {
  version: Version;
  onPreview: (preview: DraftPreview | undefined) => void;
  onSave: (version: { id: string; version: number }) => void;
}) {
  const endpoint = `/translations/${version.id}/highlights`;
  const highlights = useData<Mark[]>(endpoint);
  const action = useAction();
  const [selected, setSelected] = useState(0);
  const [edits, setEdits] = useState<Record<number, MarkEdit>>({});
  const [previewStatus, setPreviewStatus] = useState("");
  const preview = useRef("");
  const previewRequest = useRef(Promise.resolve());
  const items = highlights.data ?? [];
  const item = items[selected];
  const active = item && (edits[item.id] ?? { id: item.id, text: item.text, confirmed: false });
  const changes = Object.values(edits);
  const valid = changes.every(change => change.text.trim().length > 0);

  useEffect(() => () => {
    if (preview.current) URL.revokeObjectURL(preview.current);
  }, []);

  useEffect(() => {
    let current = true;
    const changes = Object.values(edits);
    if (!changes.length) {
      if (preview.current) URL.revokeObjectURL(preview.current);
      preview.current = "";
      onPreview(undefined);
      return;
    }
    if (!changes.every(change => change.text.trim())) return;
    const timer = window.setTimeout(() => {
      setPreviewStatus("Updating preview…");
      previewRequest.current = previewRequest.current.then(async () => {
        if (!current) return;
        try {
          const response = await fetch(API + endpoint + "/preview", {
            method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
            body: JSON.stringify({ edits: changes }),
          });
          if (!response.ok) throw new Error();
          const blob = await response.blob();
          if (!current) return;
          if (preview.current) URL.revokeObjectURL(preview.current);
          preview.current = URL.createObjectURL(blob);
          onPreview({ url: preview.current, blob });
          setPreviewStatus("Preview updated");
        } catch {
          if (current) setPreviewStatus("Preview unavailable. You can still save your edits.");
        }
      });
    }, 850);
    return () => {
      window.clearTimeout(timer);
      current = false;
    };
  }, [edits, endpoint, onPreview]);

  function update(change: MarkEdit) {
    if (!item) return;
    setPreviewStatus("");
    setEdits(previous => {
      const next = { ...previous };
      if (!change.confirmed && change.text === item.text) delete next[change.id];
      else next[change.id] = change;
      return next;
    });
  }

  return <section className="panel stack highlight-controls" aria-label="Highlight edits">
    <div className="row between">
      <h2>Highlight edits</h2>
      {items.length > 0 && <label>Highlight<select value={selected} onChange={event => setSelected(Number(event.target.value))}>
        {items.map((mark, index) => <option key={mark.id} value={index}>
          {index + 1}. {mark.text.slice(0, 70)}{edits[mark.id]?.confirmed ? " (confirmed)" : ""}
        </option>)}
      </select></label>}
    </div>
    <State query={highlights}>
      {item && active ? <>
        <p className="muted">{item.context}</p>
        <label>Highlighted text<input value={active.text} maxLength={3000} onChange={event =>
          update({ ...active, text: event.target.value, confirmed: false })} /></label>
        <div className="row">
          <Button type="button" disabled={!selected} onClick={() => setSelected(selected - 1)}>Previous</Button>
          <Button type="button" disabled={!active.text.trim()} aria-pressed={active.confirmed} onClick={() => {
            update({ ...active, confirmed: !active.confirmed });
            if (!active.confirmed && selected + 1 < items.length) setSelected(selected + 1);
          }}>{active.confirmed ? "Mark uncertain" : "Confirm highlight"}</Button>
          <Button type="button" disabled={selected + 1 === items.length} onClick={() => setSelected(selected + 1)}>Next</Button>
          <Button type="button" variant="primary" disabled={action.busy || !changes.length || !valid} onClick={() =>
            void action.run(async () => {
              const result = await request<{ id: string; version: number }>(endpoint, "POST", { edits: changes });
              onSave(result);
            }, "New version saved.")}>Save as new version</Button>
          <span role="status" className="muted">{changes.length ? previewStatus : ""}</span>
        </div>
      </> : <p className="muted">No editable highlights in this version.</p>}
    </State>
    {action.status}
  </section>;
}

function CorrectionPanel({ version }: { version: Version }) {
  const endpoint = `/translations/${version.id}/corrections`;
  const diff = useData<CorrectionReview>(endpoint);
  const action = useAction();
  return <section className="panel stack">
    <h2>Review corrections</h2>
    <State query={diff}>
      {diff.data?.base_version != null && <p className="muted">Compared with Version {diff.data.base_version}. Confirm only values you’ve checked against the source.</p>}
      {diff.data?.changes.length ? <div className="table-wrap"><table>
        <thead><tr><th>Field</th><th>Before</th><th>Corrected</th><th>Source</th><th>Knowledge base</th></tr></thead>
        <tbody>{diff.data.changes.map(change => <tr key={change.fact_id}>
          <th scope="row">{change.label}</th><td>{change.before}</td><td>{change.after}</td>
          <td><a href={`${API}/uploads/${change.upload_id}/pages/${change.page}`} target="_blank" rel="noreferrer">Page {change.page}</a></td>
          <td>{change.confirmed ? <span className="pill">Confirmed</span> : <Button type="button" disabled={action.busy}
            aria-label={`Confirm ${change.label} in knowledge base`} onClick={() => void action.run(() =>
              request(`${endpoint}/${change.fact_id}/confirm`, "POST"), "Correction confirmed in the knowledge base.")}>Confirm</Button>}</td>
        </tr>)}</tbody>
      </table></div> : <p className="muted">No changes could be matched to a unique, current source fact.</p>}
    </State>
    {action.status}
  </section>;
}

function ProfileFactRow({ fact, review, disabled }: {
  fact: ProfileFact; review: (status: string, value?: string) => void; disabled: boolean;
}) {
  return <tr>
    <th scope="row">{fact.label}</th>
    <td>{fact.value}
      {fact.extracted_value !== fact.value && <small className="muted">Extracted value {fact.extracted_value}</small>}
      {fact.confirmed_from_translation_id && <small className="muted">Confirmed from corrected DOCX</small>}
    </td>
    <td><a href={`${API}/uploads/${fact.source.upload_id}/pages/${fact.source.page}`} target="_blank" rel="noreferrer">
      {fact.source.title}, source page {fact.source.page}</a>
      {fact.source.revision !== fact.source.current_revision && <span className="muted">Earlier grouping</span>}
    </td>
    <td><span className="pill">{label(fact.review_status)}</span>
      {fact.conflict && <small>Conflicting evidence</small>}</td>
    <td>{!disabled && <details>
      <summary>Review fact</summary>
      <form className="stack" onSubmit={event => {
        event.preventDefault();
        review("CONFIRMED", String(new FormData(event.currentTarget).get("value")));
      }}>
        <label>{fact.label}<input name="value" defaultValue={fact.value} maxLength={1000} required /></label>
        <div className="row">
          <Button>{fact.review_status === "CONFIRMED" ? "Save confirmed fact" : "Confirm fact"}</Button>
          {fact.review_status !== "DISMISSED" && <Button type="button" onClick={() => review("DISMISSED")}>Dismiss fact</Button>}
        </div>
      </form>
    </details>}</td>
  </tr>;
}

function KnowledgeBase({ person, documents }: { person: Person; documents: DocumentRow[] }) {
  const endpoint = `/students/${person.id}/profile`;
  const profile = useData<Profile>(endpoint, 5000);
  const action = useAction();
  const confirmed = documents.filter(row => row.grouping_status === "CONFIRMED" && !row.archived_at).map(row => ({ row,
    status: profile.data?.extractions.find(item => item.document_id === row.id && item.revision === row.revision)?.status,
  }));
  const sourceStatus = (status?: string) => {
    if (status === "SUCCEEDED") return "Profile checked";
    if (status === "FAILED") return "Profile extraction failed";
    if (status === "UNAVAILABLE") return "No profile data for this translation";
    if (status === "CANCELLED") return "Profile extraction cancelled";
    return status ? label(status) : "Translate to populate profile";
  };
  return <State query={profile}><div className="stack">
    <div className="panel stack">
      <h2>Source documents</h2>
      <p className="muted">Facts appear here automatically as documents are translated.</p>
      {confirmed.map(({ row, status }) => <div key={row.id} className="row between"><span>{row.title}</span>
        <span className="pill">{sourceStatus(status)}</span>
      </div>)}
    </div>
    {action.status}
    {profile.data?.sections.map(section => <section key={section.id} className="panel stack">
      <h2>{section.title}</h2>
      {section.facts.length ? <div className="table-wrap"><table><thead><tr>
        <th>Field</th><th>Value</th><th>Source</th><th>Status</th><th>Actions</th>
      </tr></thead><tbody>{section.facts.map(fact => <ProfileFactRow key={`${fact.id}:${fact.value}:${fact.review_status}`}
        fact={fact} disabled={action.busy || !!person.archived_at} review={(status, value) => void action.run(() =>
          request(`${endpoint}/facts/${fact.id}/review`, "POST", { status, value }), "Profile fact saved.")} />)}</tbody></table></div>
        : <p className="muted">No facts recorded.</p>}
    </section>)}
  </div></State>;
}

function PersonWorkspace({ id, initialTab = "Documents", role }: { id: string; initialTab?: string; role: "translator" | "admin" }) {
  const person = useData<Person>(`/students/${id}`);
  const documents = useData<DocumentRow[]>(`/students/${id}/documents`, 5000);
  const originals = useData<Original[]>(`/students/${id}/uploads`, 5000);
  const [tab, setTab] = useState(initialTab);
  const [modal, setModal] = useState("");
  const settings = useData<{ verification_default: boolean }>("/settings");
  const [verificationOverride, setVerify] = useState<boolean>();
  const verify = verificationOverride ?? settings.data?.verification_default ?? false;
  const [selection, setSelection] = useState<string[]>([]);
  const [inspection, setInspection] = useState<DocumentRow[]>([]);
  const action = useAction();
  const groupingAction = useAction();
  const router = useRouter();
  const admin = role === "admin";
  const automation = admin && !person.data?.managed;
  const selectedForReview = documents.data?.filter(row => selection.includes(row.id) &&
    row.grouping_status === "REVIEW_REQUIRED" && !row.archived_at) ?? [];
  function confirmGrouping(translation: "always" | "none") {
    void groupingAction.run(async () => {
      const result = await request<{ jobs: string[] }>(`/students/${id}/confirm-grouping`, "POST", {
        documents: inspection.map(({ id, revision }) => ({ id, revision })), translation,
      });
      setInspection([]);
      return result;
    }, result => result.jobs.length ? "Grouping confirmed. Translation queued." : "Grouping confirmed.");
  }
  return <State query={person}>{person.data && <div className="stack page-stack">
    <Link className="text-link back-link" href="/students"><ArrowLeft size={15} aria-hidden="true" /> Students</Link>
    <PageHeader title={person.data.full_name} description={[person.data.reference_code, `Created ${displayDate(person.data.created_at)}`].filter(Boolean).join(" · ")}>
      {person.data.archived_at && <StatusBadge value="archived">Archived</StatusBadge>}
      {admin && <>
        <Button onClick={() => setModal("edit")}>Edit student</Button>
        <Button onClick={() => setModal("translator")}>Assign translator</Button>
        {person.data.student_account && <Button onClick={() => setModal("account")}>Manage student login</Button>}
      </>}
      {admin && <Button variant="primary" disabled={!!person.data.archived_at}
        onClick={() => setModal("upload")}><UploadCloud size={18} aria-hidden="true" /> Upload files</Button>}
    </PageHeader>
    <div className="tabs" role="group" aria-label="Workspace sections">{["Documents", "Knowledge base", "Original uploads", "Translation history", "Activity"].map(name =>
      <Button key={name} variant="ghost" aria-pressed={name === tab} onClick={() => setTab(name)}>{name}</Button>)}</div>
    {action.status}{inspection.length === 0 && groupingAction.status}
    {tab === "Documents" && <>
      <div className="row between document-toolbar"><h2>Documents <span className="pill">{documents.data?.length ?? 0}</span></h2><div className="row">
        <label className="row"><input type="checkbox" checked={verify} onChange={event => setVerify(event.target.checked)} /> Verify translation</label>
        <Button onClick={() => setModal("group")} disabled={!originals.data?.length || !!person.data.archived_at}>Edit grouping</Button>
        {selectedForReview.length > 0 && <Button disabled={groupingAction.busy || !!person.data.archived_at || selectedForReview.length !== selection.length}
          onClick={() => setInspection(selectedForReview)}>{automation ? "Confirm & Translate selected" : "Inspect selected groups"}</Button>}
        <Button disabled={action.busy} onClick={() => void action.run(() =>
          request(`/students/${id}/export`, "POST", { documents: selection.length ? selection : null }), "ZIP export queued. Follow it in Activity.")}>{selection.length ? "Export selected" : "Export all"}</Button></div></div>
      <State query={documents} empty={!documents.data?.length} emptyTitle="No documents yet" emptyDescription="Upload files to identify, group, and translate source pages.">
        <div className="panel table-wrap document-table" tabIndex={0} role="region" aria-label="Documents table"><table role="table">
        <thead role="rowgroup"><tr role="row"><th scope="col"><span className="sr-only">Select</span></th><th scope="col">Document</th><th scope="col">Original</th><th scope="col">Grouping</th><th scope="col">Translation</th><th scope="col">Human review</th><th scope="col">Actions</th></tr></thead>
        <tbody role="rowgroup">{documents.data?.map(row => <tr key={row.id} role="row">
          <td><input type="checkbox" aria-label={`Select ${row.title}`} checked={selection.includes(row.id)} onChange={event =>
            setSelection(event.target.checked ? [...selection, row.id] : selection.filter(value => value !== row.id))} /></td>
          <td><strong>{row.title}</strong><small className="muted">{row.document_type}</small>{row.created_at && <small className="muted">{displayDate(row.created_at)}</small>}</td>
          <td><span className="cell-label" aria-hidden="true">Original</span>{[...new Set(row.pages.map(page => page[0]))].map(uploadId => <div key={uploadId}><a href={`${API}/uploads/${uploadId}/download`}>
            {originals.data?.find(item => item.id === uploadId)?.original_filename ?? "Original"}</a></div>)}<small className="muted">{row.pages.length} {row.pages.length === 1 ? "page" : "pages"}</small></td>
          <td><span className="cell-label" aria-hidden="true">Grouping</span><StatusBadge value={row.grouping_status}>{groupingLabel(row.grouping_status)}</StatusBadge>{row.archived_at && <small>Archived</small>}</td>
          <td><span className="cell-label" aria-hidden="true">Translation</span><StatusBadge value={row.processing ?? (row.latest ? "available" : "")}>{row.processing ? label(row.processing) : row.latest ? "available" : "not queued"}</StatusBadge>
            {row.latest && <small><a href={`${API}/translations/${row.latest.id}/download`}>DOCX v{row.latest.version}</a>
              {row.latest.source_revision !== row.revision && " · Earlier grouping"}</small>}</td>
          <td><span className="cell-label" aria-hidden="true">Human review</span>{(row.workflow_status ?? row.latest?.review_status) ? <StatusBadge value={row.workflow_status ?? row.latest?.review_status ?? ""}>{workflowLabel(row.workflow_status ?? row.latest?.review_status)}</StatusBadge> : "—"}</td>
          <td><div className="document-actions">
            <Link className="text-link" href={`/students/${id}/review/${row.id}`}>Preview and review <ArrowRight size={14} aria-hidden="true" /></Link>
            {row.grouping_status === "REVIEW_REQUIRED" && <Button disabled={groupingAction.busy || !!row.archived_at || !!person.data?.archived_at}
              onClick={() => setInspection([row])}>{automation ? "Confirm & Translate" : "Inspect grouping"}</Button>}
            {row.grouping_status === "CONFIRMED" && <Button disabled={action.busy || !!row.archived_at || !!person.data?.archived_at || pendingTranslation(row.processing) || (!automation && row.latest?.review_status === "IN_REVIEW")}
              onClick={() => void action.run(() => request(`/documents/${row.id}/translate`, "POST", { verify }), "Translation queued.")}>{automation ? "Translate again / queue" : row.latest ? "Translate again" : "Start translation"}</Button>}
            {admin && row.latest && row.latest.source_revision === row.revision && row.latest.review_status !== "UNREVIEWED" &&
              <Button onClick={() => setModal(`reviewer:${row.id}`)}>Assign reviewer</Button>}
            {admin && <div className="row"><Button variant="ghost" disabled={action.busy} onClick={() => void action.run(() => request(`/documents/${row.id}/archive`, "POST"),
              row.archived_at ? "Document restored." : "Document archived.")}>{row.archived_at ? "Restore" : "Archive"}</Button>
            <Button variant="ghost" className="danger" disabled={action.busy} onClick={() => setModal(`document:${row.id}`)}>Delete</Button></div>}
          </div></td>
        </tr>)}</tbody>
      </table></div></State></>}
    {tab === "Knowledge base" && <State query={documents}><KnowledgeBase person={person.data} documents={documents.data ?? []} /></State>}
    {tab === "Original uploads" && <State query={originals} empty={!originals.data?.length} emptyTitle="No original uploads"><div className="panel record-list">
      {originals.data?.map(row => <div className="row between record-row" key={row.id}><div><strong>{row.original_filename}</strong><p className="muted">{row.page_count} {row.page_count === 1 ? "page" : "pages"}</p></div>
        <div className="row"><a href={`${API}/uploads/${row.id}/pages/1`} target="_blank" rel="noreferrer">Preview first page</a>
          <a href={`${API}/uploads/${row.id}/download`}>Download original</a></div></div>)}</div></State>}
    {tab === "Translation history" && <State query={documents} empty={!documents.data?.length} emptyTitle="No translation history"><div className="panel record-list">
      {documents.data?.map(row => <Link className="row between record-row" key={row.id} href={`/students/${id}/review/${row.id}`}>{row.title}<span className="text-link">Versions and review <ArrowRight size={15} aria-hidden="true" /></span></Link>)}</div></State>}
    {tab === "Activity" && <Queue person={id} />}
    {modal === "upload" && <UploadModal id={id} close={() => setModal("")} automation={automation} />}
    {modal === "group" && <GroupModal person={id} originals={originals.data ?? []} documents={documents.data ?? []} close={() => setModal("")} />}
    {inspection.length > 0 && <InspectGrouping documents={inspection} originals={originals.data ?? []}
      close={() => setInspection([])} automation={automation} confirm={confirmGrouping} busy={groupingAction.busy} status={groupingAction.status} />}
    {modal === "translator" && <AssignmentModal role="translator" path={`/students/${id}/translator`}
      current={person.data.translator_id} close={() => setModal("")} />}
    {modal === "account" && person.data.student_account && <AccountModal account={person.data.student_account} close={() => setModal("")} />}
    {modal.startsWith("reviewer:") && <AssignmentModal role="reviewer" path={`/documents/${modal.slice(9)}/reviewer`}
      current={documents.data?.find(row => row.id === modal.slice(9))?.reviewer_id} close={() => setModal("")} />}
    {modal === "edit" && <Modal title="Edit student" close={() => setModal("")}><form className="stack" onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      void action.run(async () => {
        await request(`/students/${id}`, "PATCH", { full_name: data.get("name"), reference_code: data.get("ref"), notes: data.get("notes"), archived: data.has("archived") });
        setModal("");
      }, "Workspace saved.");
    }}>
      <label>Full name<input name="name" required maxLength={160} defaultValue={person.data.full_name} /></label>
      <label>Reference code<input name="ref" maxLength={80} defaultValue={person.data.reference_code} /></label>
      <label>Notes<textarea name="notes" maxLength={4000} defaultValue={person.data.notes} /></label>
      <label className="row"><input type="checkbox" name="archived" defaultChecked={!!person.data.archived_at} /> Archived</label>
      <div className="row between"><Button variant="primary" disabled={action.busy}>Save</Button>
        <Button type="button" onClick={() => setModal("delete")}>Delete workspace</Button></div>
    </form></Modal>}
    {modal === "delete" && <Modal title="Delete workspace" close={() => setModal("")}><p>This removes access to the student, uploads, documents, translations and exports. Stored records and files remain on the server until an administrator removes them.</p>
      <Button disabled={action.busy} onClick={() => void action.run(async () => {
        await request(`/students/${id}`, "DELETE"); router.push("/students");
      }, "Workspace deleted.")}>Confirm deletion</Button></Modal>}
    {modal.startsWith("document:") && <Modal title="Delete document" close={() => setModal("")}>
      <p>This removes access to the logical document and its versions. Original uploads remain in the workspace.</p>
      <Button disabled={action.busy} onClick={() => void action.run(async () => {
        await request(`/documents/${modal.slice(9)}`, "DELETE"); setModal("");
      }, "Document deleted.")}>Confirm deletion</Button>
    </Modal>}
  </div>}</State>;
}

function workflowLabel(status?: string | null) {
  switch (status) {
    case "APPROVED": return "Approved";
    case "IN_REVIEW": return "In review";
    case "CORRECTION_REQUIRED": return "Corrections requested";
    case "UNREVIEWED": return "Translation draft";
    case "AWAITING_TRANSLATOR": return "Awaiting translator";
    case "AWAITING_REVIEWER": return "Awaiting reviewer";
    default: return "Awaiting translation";
  }
}

function ClientWorkspace({ id, role }: { id: string; role: "consultancy" | "student" | "reviewer" }) {
  const reviewer = role === "reviewer";
  const canEdit = role === "consultancy";
  const student = useData<Person>(`/students/${id}`);
  const [tab, setTab] = useState("Documents");
  const [offset, setOffset] = useState(0);
  const [modal, setModal] = useState("");
  const documents = useData<DocumentRow[]>(`/students/${id}/documents?offset=${offset}`, 5000);
  const originals = useData<Original[]>(`/students/${id}/uploads`, 5000, tab === "Original uploads");
  const action = useAction();
  const person = student.data;
  return <State query={student}>{person && <div className="stack page-stack">
    {role !== "student" && <Link className="text-link back-link" href="/students"><ArrowLeft size={15} aria-hidden="true" /> Students</Link>}
    <PageHeader title={role === "student" ? "My documents" : person.full_name} description={role === "student" ? person.full_name : person.reference_code || undefined}>
      {canEdit && <Button onClick={() => setModal("edit")}>Edit student</Button>}
      {canEdit && person.student_account && <Button onClick={() => setModal("account")}>Manage student login</Button>}
      {!reviewer && <Button variant="primary" disabled={!!person.archived_at} onClick={() => setModal("upload")}>
        <UploadCloud size={18} aria-hidden="true" /> Upload files</Button>}
    </PageHeader>
    {!reviewer && <div className="tabs" role="group" aria-label="Workspace sections">
      {["Documents", "Original uploads", "Activity"].map(name => <Button key={name} variant="ghost"
        aria-pressed={name === tab} onClick={() => setTab(name)}>{name}</Button>)}
    </div>}
    {tab === "Documents" && <>
      <State query={documents} empty={!documents.data?.length}
        emptyTitle={reviewer ? "No documents assigned for review" : "No documents yet"}
        emptyDescription={reviewer ? undefined : "Uploaded files appear here after identification. Follow identification in Activity."}>
        <div className="panel record-list">{documents.data?.map(row => {
          const status = row.workflow_status ?? row.latest?.review_status;
          const progress = pendingTranslation(row.processing) ? "Translation processing"
            : row.processing === "FAILED" ? "Translation processing failed"
            : row.grouping_status === "REVIEW_REQUIRED" ? "Grouping needs confirmation"
            : workflowLabel(status);
          return <div className="row between record-row" key={row.id}>
            <div><strong>{row.title}</strong><p className="muted">{row.document_type} · {row.pages.length} {row.pages.length === 1 ? "page" : "pages"}</p></div>
            <div className="row"><StatusBadge value={status ?? row.processing ?? ""}>{progress}</StatusBadge>
              {reviewer ? <Button asChild><Link href={`/students/${id}/review/${row.id}`}>Open review</Link></Button>
                : row.latest && <Button asChild><a href={`${API}/translations/${row.latest.id}/download`}>Download approved DOCX</a></Button>}
            </div>
          </div>;
        })}</div>
      </State>
      {(offset > 0 || documents.data?.length === 100) && <div className="row">
        <Button disabled={!offset} onClick={() => setOffset(offset - 100)}>Previous page</Button>
        <Button disabled={documents.data?.length !== 100} onClick={() => setOffset(offset + 100)}>Next page</Button>
      </div>}
    </>}
    {tab === "Original uploads" && <State query={originals} empty={!originals.data?.length} emptyTitle="No original uploads">
      <div className="panel record-list">{originals.data?.map(row => <div className="row between record-row" key={row.id}>
        <strong>{row.original_filename}</strong><a href={`${API}/uploads/${row.id}/download`}>Download original</a>
      </div>)}</div>
    </State>}
    {tab === "Activity" && <Queue person={id} client />}
    {modal === "upload" && <UploadModal id={id} close={() => setModal("")} />}
    {modal === "account" && person.student_account && <AccountModal account={person.student_account} close={() => setModal("")} />}
    {modal === "edit" && <Modal title="Edit student" close={() => setModal("")}><form className="stack" onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      void action.run(async () => {
        await request(`/students/${id}`, "PATCH", { full_name: data.get("name"), reference_code: data.get("ref"), notes: data.get("notes") });
        setModal("");
      }, "Student saved.");
    }}>
      <label>Full name<input name="name" required maxLength={160} defaultValue={person.full_name} /></label>
      <label>Reference code<input name="ref" maxLength={80} defaultValue={person.reference_code} /></label>
      <label>Notes<textarea name="notes" maxLength={4000} defaultValue={person.notes} /></label>
      {action.status}<Button variant="primary" disabled={action.busy}>Save student</Button>
    </form></Modal>}
  </div>}</State>;
}

function StudentHome() {
  const students = useData<Person[]>("/students");
  return <State query={students} empty={!students.data?.length} emptyTitle="Student workspace unavailable">
    {students.data?.[0] && <ClientWorkspace id={students.data[0].id} role="student" />}
  </State>;
}

function Notices() {
  const query = useData<Notice[]>("/notifications", 20000);
  const action = useAction();
  return <State query={query} empty={!query.data?.length} emptyTitle="No notifications yet" emptyDescription="Updates about your documents and jobs will appear here."><div className="panel record-list">{action.status}
    {!!query.data?.some(row => !row.read_at) && <div className="record-row"><Button disabled={action.busy} onClick={() => void action.run(() =>
      request("/notifications/read-all", "POST"), "Notifications marked as read.")}>Mark all read</Button></div>}
    {query.data?.map(row => <div className="row between record-row" key={row.id}><div className="row notice-content">
      <span className="person-icon"><Bell size={17} aria-hidden="true" /></span>
      <div><strong>{row.title}</strong><p className="muted">{displayDate(row.created_at)}</p></div>
    </div>
      {!row.read_at && <Button disabled={action.busy} onClick={() => void action.run(() =>
        request(`/notifications/${row.id}/read`, "POST"), "Notification marked as read.")}>Mark read</Button>}</div>)}
  </div></State>;
}

function SettingsPage() {
  const query = useData<{ timezone: string; max_upload_bytes: number; verification_default: boolean }>("/settings");
  const router = useRouter();
  const cache = useQueryClient();
  const action = useAction();
  return <div className="stack page-stack"><PageHeader title="Settings" description="View the defaults applied to this workspace." /><State query={query}>{query.data && <dl className="panel record-list settings-list">
    <div className="record-row row between"><dt>Display timezone</dt><dd className="muted">{query.data.timezone}</dd></div>
    <div className="record-row row between"><dt>Maximum file size</dt><dd className="muted">{query.data.max_upload_bytes.toLocaleString()} bytes</dd></div>
    <div className="record-row row between"><dt>Verification default</dt><dd><StatusBadge value={query.data.verification_default ? "active" : ""}>{query.data.verification_default ? "Enabled" : "Disabled"}</StatusBadge></dd></div>
  </dl>}</State>
    <form className="panel record-row stack" onSubmit={event => {
      event.preventDefault();
      const data = new FormData(event.currentTarget);
      void action.run(async () => {
        await request("/auth/password", "POST", { current_password: data.get("current"), password: data.get("password") });
        cache.clear();
        router.replace("/login");
      }, "Password changed.");
    }}>
      <h2>Change password</h2>
      <label>Current password<input name="current" type="password" required maxLength={256} autoComplete="current-password" /></label>
      <label>New password<input name="password" type="password" required minLength={12} maxLength={256} autoComplete="new-password" /></label>
      <div><Button variant="primary" disabled={action.busy}>Change password</Button></div>{action.status}
    </form>
  </div>;
}

function Records({ audit }: { audit: boolean }) {
  type RecordRow = { id: string; model?: string; operation?: string; input_tokens?: number; output_tokens?: number; cached_input_tokens?: number; reasoning_tokens?: number | null; processing_duration_ms?: number | null; attempt_number?: number | null; action?: string; resource_id?: string; created_at: string };
  const query = useData<RecordRow[]>(audit ? "/audit" : "/usage");
  return <State query={query} empty={!query.data?.length} emptyTitle={audit ? "No audit entries yet" : "No usage recorded yet"}><div className="panel record-list">
    {!audit && <p className="record-row muted">Estimated cost unavailable.</p>}
    {query.data?.map(row => <div key={row.id} className="row between record-row"><span>{audit ? `${row.action} · ${row.resource_id ?? "—"}` :
      [row.operation && label(row.operation), row.model, `${row.input_tokens} input`, `${row.output_tokens} output`,
        `${row.cached_input_tokens} cached`, row.reasoning_tokens != null && `${row.reasoning_tokens} reasoning`,
        row.processing_duration_ms != null && `${(row.processing_duration_ms / 1000).toFixed(1)} s`,
        row.attempt_number != null && `attempt ${row.attempt_number}`].filter(Boolean).join(" · ")}</span>
      <span className="muted">{displayDate(row.created_at)}</span></div>)}
  </div></State>;
}

function PrivateWorkspace({ route }: { route: string[] }) {
  const router = useRouter();
  const cache = useQueryClient();
  const session = useData<{ username: string; display_name: string; role: Role }>("/auth/me");
  const notices = useData<Notice[]>("/notifications", 20000);
  const [toast, setToast] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const menuToggle = useRef<HTMLButtonElement>(null);
  const action = useAction();
  const current = route[0] === "people" ? "students" : route[0] ?? "";
  const role = session.data?.role;
  const admin = role === "admin";
  const mayEdit = admin || role === "translator";
  const browseConsultancies = mayEdit || role === "reviewer";
  useEffect(() => {
    if (session.error?.message === "Sign in required") router.replace("/login");
  }, [session.error, router]);
  useEffect(() => {
    if (!session.data) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const source = new EventSource(`${API}/events`);
    source.onmessage = event => {
      const entries: Notice[] = JSON.parse(event.data);
      const previous = cache.getQueryData<Notice[]>(["/notifications"]);
      cache.setQueryData(["/notifications"], entries);
      const latest = entries.find(item => !item.read_at && !previous?.some(existing => existing.id === item.id));
      if (latest) {
        setToast(latest.title);
        clearTimeout(timer);
        timer = setTimeout(() => setToast(""), 6000);
      }
    };
    return () => { source.close(); clearTimeout(timer); };
  }, [cache, session.data]);
  const nav = [
    ...(admin ? [{ path: "", text: "Dashboard", icon: LayoutDashboard }] : []),
    role === "student" ? { path: "", text: "My documents", icon: FileStack } : { path: "students", text: "Students", icon: UserRound },
    ...(browseConsultancies ? [{ path: "consultancies", text: "Consultancies", icon: Building2 }] : []),
    ...(mayEdit ? [{ path: "queue", text: "Processing queue", icon: ClipboardList }] : []),
    { path: "notifications", text: "Notifications", icon: Bell },
    ...(mayEdit ? [{ path: "usage", text: "Usage", icon: FolderOpen }] : []),
    { path: "settings", text: "Settings", icon: SettingsIcon },
    ...(admin ? [{ path: "accounts", text: "Accounts", icon: UserRound }, { path: "audit", text: "Audit log", icon: ClipboardList }] : []),
  ];
  const unread = notices.data?.filter(row => !row.read_at).length ?? 0;
  return <State query={session}><div className="shell">
    <a className="skip-link" href="#main-content">Skip to content</a>
    <aside className="sidebar" onKeyDown={event => {
      if (event.key === "Escape" && menuOpen) { setMenuOpen(false); menuToggle.current?.focus(); }
    }}>
    <div className="sidebar-heading">
      <Link href="/" className="home-link" onClick={() => setMenuOpen(false)}><Brand /></Link>
      <button ref={menuToggle} type="button" className="btn ghost menu-toggle" aria-label={menuOpen ? "Close navigation" : "Open navigation"}
        aria-controls="sidebar-menu" aria-expanded={menuOpen} onClick={() => setMenuOpen(!menuOpen)}>
        {menuOpen ? <X size={21} aria-hidden="true" /> : <Menu size={21} aria-hidden="true" />}
      </button>
    </div>
    <div className="sidebar-menu" id="sidebar-menu" data-open={menuOpen}>
    <nav className="navigation" aria-label="Main navigation">
      {nav.map(({ path, text, icon: Icon }) => <Link href={`/${path}`} key={path} aria-current={current === path || (!current && !admin && path === "students") ? "page" : undefined} onClick={() => setMenuOpen(false)}>
        <Icon size={18} aria-hidden="true" /> {text}{path === "notifications" && unread > 0 && <span className="nav-count" aria-label={`${unread} unread`}>{unread}</span>}
      </Link>)}
    </nav>
    <footer className="sidebar-account">
      <div className="account-identity"><span className="avatar" aria-hidden="true">{session.data?.display_name.trim().slice(0, 1).toUpperCase() || "?"}</span>
        <div><strong>{session.data?.display_name}</strong><small>{session.data?.role}</small></div></div>
      <div><Button variant="ghost" disabled={action.busy} onClick={() => void action.run(async () => {
        await request("/auth/logout", "POST"); router.replace("/login"); router.refresh(); cache.clear();
      }, "Signed out.")}><LogOut size={16} /> Sign out</Button></div>{action.status}</footer>
    </div>
  </aside><div className="workspace-main"><main id="main-content" tabIndex={-1} className="content">
    {role && current === "" && (role === "student" ? <StudentHome /> : <Students dashboard={admin} role={role} />)}
    {role && current === "students" && (route[1] ? route[2] === "review" && route[3] && (mayEdit || role === "reviewer") ? (
      mayEdit && route[4] === "highlights" && route[5]
        ? <HighlightReviewScreen key={route[3]} person={route[1]} id={route[3]} versionId={route[5]} />
        : mayEdit && route[4] === "edit" && route[5]
        ? <WordEditorScreen key={route[5]} person={route[1]} id={route[3]} versionId={route[5]} />
        : <ReviewScreen key={`${route[3]}:${route[4] ?? ""}`} person={route[1]} id={route[3]} initialVersion={route[4]} role={role} />
    ) : role === "admin" || role === "translator"
      ? <PersonWorkspace key={`${route[1]}:${route[2] ?? ""}`} id={route[1]} initialTab={route[2] === "knowledge-base" ? "Knowledge base" : "Documents"} role={role} />
      : <ClientWorkspace key={route[1]} id={route[1]} role={role} />
    : role === "student" ? <StudentHome /> : <Students dashboard={false} role={role} />)}
    {role && browseConsultancies && current === "consultancies" && (route[1]
      ? <Students key={route[1]} dashboard={false} role={role} consultancyId={route[1]} />
      : <Consultancies />)}
    {mayEdit && current === "queue" && <div className="stack page-stack"><PageHeader title="Processing queue" description="Track and manage document processing and export jobs." /><Queue /></div>}
    {current === "notifications" && <div className="stack page-stack"><PageHeader title="Notifications" /><Notices /></div>}
    {((mayEdit && current === "usage") || (admin && current === "audit")) && <div className="stack page-stack">
      <PageHeader title={current === "usage" ? "Usage" : "Audit log"} description={current === "usage" ? "Review model activity and token consumption." : "Review recorded workspace actions."} /><Records audit={current === "audit"} />
    </div>}
    {current === "settings" && <SettingsPage />}
    {current === "accounts" && admin && session.data && <AccountsPage username={session.data.username} />}
    {current && current !== "students" && !nav.some(item => item.path === current) && <PageHeader title="Page unavailable"><Button asChild><Link href="/">Back to workspace</Link></Button></PageHeader>}
  </main></div>{toast && <div role="status" className="toast panel row">{toast}<Button variant="ghost" aria-label="Dismiss notification" onClick={() => setToast("")}><X size={16} /></Button></div>}</div></State>;
}

export function WorkspaceApp({ route }: { route: string[] }) {
  const [client] = useState(() => new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 2000 } } }));
  return <QueryClientProvider client={client}>{route[0] === "login" ? <Login /> : <PrivateWorkspace route={route} />}</QueryClientProvider>;
}
