import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { strFromU8, strToU8, unzipSync, zipSync } from "fflate";
import type { DocumentRow, ProfileFact } from "../app/client";

function samplePdf(pages: 1 | 2 = 2) {
  const stream = "BT /F1 20 Tf 20 100 Td (Synthetic preview) Tj ET";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    `<< /Type /Pages /Kids [${pages === 2 ? "3 0 R 6 0 R" : "3 0 R"}] /Count ${pages} >>`,
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 250 150] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`,
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 250 150] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
  ];
  let data = "%PDF-1.4\n";
  const offsets = objects.map((object, index) => {
    const offset = data.length;
    data += `${index + 1} 0 obj\n${object}\nendobj\n`;
    return offset;
  });
  const xref = data.length;
  const size = objects.length + 1;
  data += `xref\n0 ${size}\n0000000000 65535 f \n${offsets.map(offset => String(offset).padStart(10, "0") + " 00000 n \n").join("")}trailer\n<< /Size ${size} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(data);
}

test("staff and student see the actions available at each review stage", async ({ page, context }, testInfo) => {
  const student = { id: "student-one", full_name: "Synthetic Student", reference_code: "APP-24",
    created_at: "2026-01-01T00:00:00Z", managed: true };
  const document = { id: "document-one", title: "Academic transcript", document_type: "academic",
    pages: [["synthetic-upload", 1]], grouping_status: "CONFIRMED", revision: 1 };
  const account = { id: "consultancy-one", username: "demo-consultancy", display_name: "Demo Consultancy",
    is_active: true, role: "consultancy" };
  let registered = false;
  let staffCreated = false;
  let role = "admin";
  let status = "";
  const version = () => ({ id: "version-one", version: 1, source_revision: 1, review_status: status,
    review_notes: "", has_preview: true });
  await context.addCookies([{ name: "ndi_session", value: "synthetic", url: "http://localhost:3000", httpOnly: true }]);
  await page.route("**/api/v1/**", async route => {
    const path = new URL(route.request().url()).pathname.replace("/api/v1", "");
    const post = route.request().method() === "POST";
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === "/auth/me") return reply({ username: role, display_name: "Demo Account", role });
    if (path === "/accounts" && post) {
      expect(route.request().postDataJSON()).toMatchObject({ username: account.username, role: "consultancy" });
      staffCreated = true;
      return reply(account);
    }
    if (path === "/accounts") return reply(staffCreated ? [account] : []);
    if (path === "/consultancies") return reply([{ ...account, student_count: Number(registered) }]);
    if (path === `/consultancies/${account.id}`) return reply({ ...account, student_count: Number(registered) });
    if (path === "/students" && post) {
      expect(route.request().postDataJSON()).toMatchObject({ full_name: student.full_name, account: { username: "demo-student" } });
      registered = true;
      return reply(student);
    }
    if (path === "/students") return reply(registered ? [student] : []);
    if (path === "/students/student-one") return reply(student);
    if (path.endsWith("/documents")) return reply([{ ...document, workflow_status: status,
      latest: status && (role === "translator" || role === "reviewer" || status === "APPROVED") ? version() : null }]);
    if (path.endsWith("/translate")) { status = "UNREVIEWED"; return reply({ id: "translation-job" }); }
    if (path.endsWith("/translations")) return reply(status ? [version()] : []);
    if (path.endsWith("/submit-review")) { status = "IN_REVIEW"; return reply({ reviewer_assigned: true }); }
    if (path.endsWith("/review") && post) {
      status = route.request().postDataJSON().status;
      return reply(version());
    }
    if (path.endsWith("/preview") || path.endsWith("/source")) return route.fulfill({ body: samplePdf(), contentType: "application/pdf" });
    return reply([]);
  });

  const capture = async (state: string, widths: number[]) => {
    if (!process.env.NDI_CAPTURE_WORKFLOW) return;
    for (const width of widths) {
      await page.setViewportSize({ width, height: width < 768 ? 844 : 900 });
      await expect(page.locator("main")).toBeVisible();
      if (state === "reviewer") {
        await expect(page.getByRole("region", { name: "Original document" }).getByRole("img")).toBeVisible();
        if (width >= 1024) {
          await expect(page.getByRole("region", { name: "Translated document" }).getByRole("img")).toBeVisible();
        }
      }
      await expect.poll(() => page.evaluate(() => window.document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await page.screenshot({ path: testInfo.outputPath(`${state}-${width}.png`), fullPage: true, animations: "disabled" });
    }
    await page.setViewportSize({ width: 1280, height: 900 });
  };
  await page.goto("/accounts");
  await page.getByRole("button", { name: "New staff account" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.getByLabel("Display name").fill(account.display_name);
  await page.getByLabel("Username").fill(account.username);
  await page.getByLabel("Initial password").fill("synthetic-initial-password");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("button", { name: "Manage demo-consultancy" })).toBeVisible();
  await capture("accounts", [768, 1440]);
  await page.getByRole("link", { name: "Consultancies" }).click();
  await expect(page.getByRole("link", { name: /Demo Consultancy.*0 students/ })).toBeVisible();

  role = "consultancy";
  await page.goto("/students");
  await page.getByRole("button", { name: "New student" }).click();
  await page.getByLabel("Full name").fill(student.full_name);
  await page.getByLabel("Username").fill("demo-student");
  await page.getByLabel("Initial password").fill("synthetic-initial-password");
  await page.getByRole("button", { name: "Create student" }).click();
  await expect(page.getByRole("heading", { name: student.full_name })).toBeVisible();
  await expect(page.getByRole("link", { name: "Consultancies" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Manage student login" })).toHaveCount(0);
  await page.getByRole("button", { name: "Upload files" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByLabel("Automatically translate confirmed groups")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Upload files" })).toBeFocused();

  role = "translator";
  await page.goto("/consultancies");
  await expect(page.getByRole("link", { name: /Demo Consultancy.*1 student/ })).toBeVisible();
  await capture("consultancies", [390, 1024, 1440]);
  await page.getByRole("link", { name: /Demo Consultancy.*1 student/ }).click();
  await expect(page.getByRole("heading", { name: "Demo Consultancy" })).toBeVisible();
  await page.getByRole("link", { name: /Synthetic Student/ }).click();
  await page.getByRole("button", { name: "Start translation" }).click();
  await page.getByRole("link", { name: "Preview and review" }).click();
  await expect(page.getByRole("link", { name: "Full edit" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Save review" })).toHaveCount(0);
  await page.getByRole("button", { name: "Submit for review" }).click();
  await expect(page.getByText("Submitted for review.")).toBeVisible();

  role = "reviewer";
  await page.goto(`/consultancies/${account.id}`);
  await page.getByRole("link", { name: /Synthetic Student/ }).click();
  await page.getByRole("link", { name: "Open review" }).click();
  await expect(page.getByRole("link", { name: "Full edit" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Save review" })).toBeVisible();
  await capture("reviewer", [390, 1024, 1440]);
  await page.getByLabel("Review status").selectOption("APPROVED");
  await page.getByRole("button", { name: "Save review" }).click();
  await expect(page.getByText("Review saved.")).toBeVisible();

  role = "student";
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "My documents" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Download approved DOCX" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Start translation" })).toHaveCount(0);
  await capture("student", [360, 390, 768, 1024, 1440, 1920]);
});

test("private navigation and document workspace", async ({ page, context }) => {
  const person = { id: "test-person", full_name: "Synthetic Workspace", reference_code: "DEMO", created_at: "2026-01-01T00:00:00Z" };
  const document = { id: "demo-document", title: "Sample certificate", document_type: "citizenship", pages: [["sample-upload", 1]], grouping_status: "REVIEW_REQUIRED", revision: 1 };
  let people: (typeof person)[] = [];
  let documents: (typeof document)[] = [];
  let reviewStatus = "UNREVIEWED";
  let layoutApplied = false;
  let previewRequests = 0;
  let corrected = false;
  let correctionConfirmed = false;
  let fact: ProfileFact | undefined;
  await page.route("**/api/v1/**", async route => {
    const url = new URL(route.request().url());
    const path = url.pathname.replace("/api/v1", "");
    const post = route.request().method() === "POST";
    const reply = (json: unknown) => route.fulfill({ json });
    if (path === "/auth/login") {
      await context.addCookies([
        { name: "ndi_session", value: "synthetic", url: url.origin, httpOnly: true },
        { name: "ndi_csrf", value: "synthetic-csrf", url: url.origin },
      ]);
      return reply({ username: "operator", role: "admin", display_name: "Demo Operator" });
    }
    if (path === "/auth/me") return reply({ username: "operator", role: "admin", display_name: "Demo Operator" });
    if (path === "/auth/logout") { await context.clearCookies(); return reply({ signed_out: true }); }
    if (path === "/students" && post) { people = [person]; return reply(person); }
    if (path === "/students") return reply(people);
    if (path === "/students/test-person") return reply(person);
    if (path.endsWith("/uploads") && post) return reply({ uploads: ["sample-upload"], duplicates: [] });
    if (path.endsWith("/identify") && post) { documents = [document]; return reply({ job_id: "identify" }); }
    if (path.endsWith("/uploads")) return reply(documents.length ? [{ id: "sample-upload", original_filename: "sample.pdf", page_count: 1 }] : []);
    if (path.endsWith("/documents")) return reply(documents);
    if (path.includes("/pages/")) return route.fulfill({ status: 404 });
    if (path.endsWith("/group")) { documents = [{ ...document, grouping_status: "CONFIRMED" }]; return reply({ documents: [document.id] }); }
    if (path.endsWith("/translate")) {
      expect(route.request().postDataJSON().layout_template_id).toBeUndefined();
      layoutApplied ||= reviewStatus === "APPROVED";
      fact ??= { id: "fact", key: "citizenship_number", label: "Citizenship number", value: "000712", extracted_value: "000712",
        review_status: "PROPOSED", conflict: false, source: { document_id: document.id, title: document.title, revision: 1,
          upload_id: "sample-upload", page: 1, current_revision: 1 } };
      return reply({ id: "translate" });
    }
    if (path.endsWith("/corrected-translation") && post) {
      expect(route.request().postData()).toMatch(/name="base_version_id"\r\n\r\nv1/);
      corrected = true;
      return reply({ id: "v2", version: 2 });
    }
    if (path.endsWith("/corrections")) return reply({ base_version: 1, changes: [
      { fact_id: "fact", label: "Citizenship number", before: "000713", after: "000731",
        upload_id: "sample-upload", page: 1, confirmed: correctionConfirmed },
    ] });
    if (path.endsWith("/corrections/fact/confirm") && fact) {
      correctionConfirmed = true;
      fact = { ...fact, value: "000731", confirmed_from_translation_id: "v2" };
      return reply({ id: "fact", value: fact.value, review_status: "CONFIRMED" });
    }
    if (path.endsWith("/translations")) return reply([
      ...(corrected ? [{ id: "v2", version: 2, source_revision: 1, correction_base_id: "v1", review_status: "UNREVIEWED",
        review_notes: "", has_preview: true }] : []),
      { id: "v1", version: 1, source_revision: 1, review_status: reviewStatus,
      review_notes: "", has_preview: true, verification_method: "targeted", profile_conflicts: 1, layout_version: 1,
      layout_status: layoutApplied ? "APPLIED" : null,
      layout_candidate_status: layoutApplied ? null : reviewStatus === "APPROVED" ? "APPROVED" : "CANDIDATE" }]);
    if (path.endsWith("/profile/extractions")) {
      throw new Error("The browser should use facts from the translation job.");
    }
    if (path.endsWith("/profile")) return reply({ sections: [{ id: "identity", title: "Identity", facts: fact ? [fact] : [],
      confirmed: fact?.review_status === "CONFIRMED" ? [{ label: fact.label, value: fact.value, conflict: false, evidence_count: 1 }] : [],
    }], extractions: fact ? [{ document_id: document.id, revision: 1, job_id: "translate", status: "SUCCEEDED" }] : [] });
    if (path.includes("/profile/facts/") && fact) { fact = { ...fact, ...route.request().postDataJSON(), review_status: "CONFIRMED" }; return reply(fact); }
    if (path.endsWith("/preview") || path.endsWith("/source")) {
      previewRequests += 1;
      return route.fulfill({ body: samplePdf(), contentType: "application/pdf" });
    }
    if (path.endsWith("/review")) { reviewStatus = "APPROVED"; return reply({ id: "v1", review_status: reviewStatus }); }
    if (path.endsWith("/download")) return route.fulfill({ body: "Mock artifact", headers: { "Content-Disposition": `attachment; filename=${path.includes("/jobs/") ? "translations.zip" : "sample.docx"}` } });
    if (path.endsWith("/export")) return reply({ id: "archive" });
    if (path === "/jobs") return reply([{ id: "archive", person_id: person.id, job_type: "export", status: "SUCCEEDED", current_stage: "completed", attempt_count: 1, created_at: person.created_at }]);
    if (path === "/events") return route.fulfill({ body: `data: ${JSON.stringify([{ id: "notice", title: "Translation completed", job_id: "translate", created_at: person.created_at }])}\n\n`, contentType: "text/event-stream" });
    return reply([]);
  });

  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);
  await page.getByLabel("Username").fill("operator");
  await page.getByLabel("Password").fill("synthetic-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();

  await page.getByRole("button", { name: "New student" }).click();
  await page.getByLabel("Full name").fill(person.full_name);
  await page.getByLabel("Reference code").fill(person.reference_code);
  await page.getByRole("dialog").getByLabel("Username").fill("demo-student");
  await page.getByLabel("Initial password").fill("synthetic-student-password");
  await page.getByRole("button", { name: "Create student" }).click();
  await expect(page.getByRole("heading", { name: person.full_name })).toBeVisible();

  await page.getByRole("button", { name: "Upload files" }).click();
  await page.locator('input[type="file"]').setInputFiles([
    { name: "front.pdf", mimeType: "application/pdf", buffer: Buffer.from("%PDF-1.4") },
    { name: "back.png", mimeType: "image/png", buffer: Buffer.from("synthetic") },
  ]);
  await page.getByRole("button", { name: "Upload 2 files" }).click();
  await expect(page.getByText("Upload processed.", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Close", exact: true }).click();
  await expect(page.getByText("Grouping Review Required")).toBeVisible();
  await page.getByRole("button", { name: "Edit grouping" }).click();
  await page.getByRole("checkbox", { name: document.title, exact: true }).check();
  await page.getByRole("button", { name: "Confirm grouping", exact: true }).click();
  await expect(page.getByText("confirmed", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Translate again / queue" }).click();
  await expect(page.getByText("Translation queued.")).toBeVisible();
  await page.getByRole("link", { name: "Preview and review" }).click();
  await expect(page.getByRole("heading", { name: "Document review" })).toBeVisible();
  await expect(page.getByText("Layout v1 saved for review")).toBeVisible();
  await expect(page.getByRole("link", { name: "Review profile evidence" })).toHaveAttribute("href", `/students/${person.id}/knowledge-base`);
  await expect(page.getByText("Targeted numeric verification")).toBeVisible();
  const originalPreview = page.getByRole("region", { name: "Original document" });
  const translatedPreview = page.getByRole("region", { name: "Translated document" });
  await expect(originalPreview.getByRole("img")).toBeVisible();
  await expect(translatedPreview.getByRole("img")).toBeVisible();
  await expect(page.getByRole("button", { name: "Compare" })).toHaveAttribute("aria-pressed", "true");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator(".review-original")).toBeVisible();
  await expect(page.locator(".review-translation")).toBeHidden();
  await expect.poll(() => page.evaluate(() => window.document.documentElement.scrollWidth)).toBe(390);
  await page.getByRole("button", { name: "Full-width translation" }).click();
  await expect(translatedPreview.getByRole("img")).toBeVisible();
  await expect(originalPreview).toBeHidden();
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.getByRole("button", { name: "Compare" }).click();
  await expect(originalPreview.getByRole("img")).toBeVisible();
  const splitWidth = await translatedPreview.evaluate(element => element.clientWidth);
  await page.getByRole("button", { name: "Full-width translation" }).click();
  await expect(originalPreview).toBeHidden();
  await expect.poll(() => translatedPreview.evaluate(element => element.clientWidth)).toBeGreaterThan(splitWidth * 1.7);
  await expect(translatedPreview.getByLabel("Zoom")).toHaveValue("page");
  await translatedPreview.getByLabel("Zoom").selectOption("100");
  await expect(translatedPreview.getByRole("img")).toHaveAttribute("width", "250");
  await translatedPreview.getByRole("button", { name: "Next page" }).click();
  await expect(translatedPreview.getByText("Page 2 of 2")).toBeVisible();
  await expect(translatedPreview.getByRole("img", { name: "Translated document, page 2" })).toBeVisible();
  await expect(translatedPreview.getByRole("button", { name: "Next page" })).toBeDisabled();
  const openPdf = translatedPreview.getByRole("link", { name: "Open translated document PDF in new tab" });
  await expect(openPdf).toHaveAttribute("href", "/api/v1/translations/v1/preview");
  await expect(openPdf).toHaveAttribute("target", "_blank");
  await page.getByRole("button", { name: "Full-width original" }).click();
  await expect(translatedPreview).toBeHidden();
  await expect(originalPreview.getByRole("img")).toBeVisible();
  await page.getByRole("button", { name: "Compare" }).click();
  await expect(originalPreview.getByText("Page 1 of 2")).toBeVisible();
  await expect(translatedPreview.getByText("Page 2 of 2")).toBeVisible();
  expect(previewRequests).toBe(2);
  await page.getByLabel("Review status", { exact: true }).selectOption("APPROVED");
  await page.getByRole("button", { name: "Save review" }).click();
  await expect(page.getByText("Review saved.")).toBeVisible();
  await expect(page.getByText("Layout v1 ready for reuse")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save layout template" })).toHaveCount(0);
  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "Download DOCX" }).click();
  expect((await download).suggestedFilename()).toBe("sample.docx");
  await page.getByRole("link", { name: "Workspace", exact: false }).click();
  await page.getByRole("button", { name: "Knowledge base" }).click();
  await expect(page.getByRole("button", { name: /extract facts/i })).toHaveCount(0);
  await expect(page.getByRole("cell", { name: "000712", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "Sample certificate, source page 1" })).toHaveAttribute("href", "/api/v1/uploads/sample-upload/pages/1");
  await page.getByText("Review fact", { exact: true }).click();
  await page.getByLabel("Citizenship number").fill("000713");
  await page.getByRole("button", { name: "Confirm fact" }).click();
  await expect(page.getByText("Profile fact saved.")).toBeVisible();
  await expect(page.getByText("Extracted value 000712")).toBeVisible();
  await page.getByRole("button", { name: "Documents", exact: true }).click();
  await expect(page.getByRole("button", { name: "Use template" })).toHaveCount(0);
  await page.getByRole("button", { name: "Translate again / queue" }).click();
  await expect(page.getByText("Translation queued.")).toBeVisible();
  await page.getByRole("link", { name: "Preview and review" }).click();
  await expect(page.getByText("Template v1 applied")).toBeVisible();
  await page.getByLabel("Corrected Word document").setInputFiles({
    name: "corrected.docx", mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    buffer: Buffer.from("Synthetic upload"),
  });
  await page.getByRole("button", { name: "Add corrected version" }).click();
  await expect(page.getByRole("heading", { name: "Review corrections" })).toBeVisible();
  await expect(page.getByRole("cell", { name: "000731" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Page 1", exact: true })).toHaveAttribute("href", "/api/v1/uploads/sample-upload/pages/1");
  await page.getByRole("button", { name: "Confirm Citizenship number in knowledge base" }).click();
  await expect(page.getByText("Correction confirmed in the knowledge base.")).toBeVisible();
  await page.getByRole("link", { name: "Workspace", exact: false }).click();
  await page.getByRole("button", { name: "Export all" }).click();
  await expect(page.getByText("ZIP export queued.", { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Activity" }).click();
  const archive = page.waitForEvent("download");
  await page.getByRole("link", { name: "Download ZIP" }).click();
  expect((await archive).suggestedFilename()).toBe("translations.zip");
  await page.getByRole("link", { name: "Notifications", exact: false }).click();
  await expect(page.getByRole("main").getByText("Translation completed", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login$/);
});

test("inspect and confirm one or several existing page groups", async ({ page, context }) => {
  const person = { id: "group-person", full_name: "Grouping workspace", reference_code: "", created_at: "2026-01-01T00:00:00Z" };
  const base = { document_type: "certificate", grouping_status: "REVIEW_REQUIRED", revision: 2,
    translation_preferences: { auto: true, verify: true } };
  const documents: DocumentRow[] = [
    { ...base, id: "single", title: "Individual certificate", pages: [["back", 2], ["front", 1]],
      latest: { id: "prior", version: 1, source_revision: 1, review_status: "APPROVED", review_notes: "", has_preview: false } },
    { ...base, id: "bulk-a", title: "Selected certificate", pages: [["front", 2]] },
    { ...base, id: "bulk-b", title: "Selected transcript", pages: [["back", 1]] },
    { ...base, id: "manual", title: "Manual certificate", pages: [["front", 1]] },
  ];
  const calls: unknown[] = [];
  await context.addCookies([{ name: "ndi_session", value: "synthetic", url: "http://localhost:3000", httpOnly: true }]);
  await page.route("**/api/v1/**", async route => {
    const path = new URL(route.request().url()).pathname.replace("/api/v1", "");
    if (path === "/auth/me") return route.fulfill({ json: { username: "operator", role: "admin", display_name: "Demo" } });
    if (path === `/students/${person.id}`) return route.fulfill({ json: person });
    if (path.endsWith("/documents")) return route.fulfill({ json: documents });
    if (path.endsWith("/uploads")) return route.fulfill({ json: [
      { id: "front", original_filename: "front.pdf", page_count: 2 },
      { id: "back", original_filename: "back.pdf", page_count: 2 },
    ] });
    if (path.endsWith("/confirm-grouping")) {
      const body = route.request().postDataJSON();
      calls.push(body);
      const jobs: string[] = [];
      for (const item of body.documents) {
        const row = documents.find(row => row.id === item.id)!;
        row.grouping_status = "CONFIRMED";
        if (body.translation === "always") {
          jobs.push(`${row.id}-job`);
          row.processing = "QUEUED";
        }
      }
      return route.fulfill({ json: { jobs } });
    }
    return route.fulfill({ json: [] });
  });
  await page.goto(`/students/${person.id}`);
  const individual = page.getByRole("row").filter({ hasText: "Individual certificate" });
  await expect(individual.getByText("Grouping Review Required")).toBeVisible();
  await individual.getByRole("button", { name: "Confirm & Translate" }).click();
  const inspect = page.getByRole("dialog", { name: "Inspect page grouping" });
  await expect(inspect.getByRole("listitem").getByRole("link")).toHaveText(["back.pdf, page 2", "front.pdf, page 1"]);
  await expect(inspect.getByText("Verification enabled")).toBeVisible();
  await inspect.getByRole("button", { name: "Close" }).click();
  expect(calls).toHaveLength(0);
  await individual.getByRole("button", { name: "Confirm & Translate" }).click();
  await inspect.getByRole("button", { name: "Confirm & Translate" }).click();
  await expect(individual.getByText("confirmed", { exact: true })).toBeVisible();
  await expect(individual.getByText("queued", { exact: true })).toBeVisible();
  await expect(individual.getByText("Approved", { exact: true })).toBeVisible();
  await expect(individual.getByRole("link", { name: "DOCX v1" })).toBeVisible();

  await page.getByRole("checkbox", { name: "Select Selected certificate" }).check();
  await page.getByRole("checkbox", { name: "Select Selected transcript" }).check();
  await page.getByRole("button", { name: "Confirm & Translate selected" }).click();
  const bulk = page.getByRole("dialog", { name: "Inspect selected page groups" });
  await expect(bulk.getByRole("heading", { name: "Selected certificate" })).toBeVisible();
  await expect(bulk.getByRole("heading", { name: "Selected transcript" })).toBeVisible();
  await bulk.getByRole("button", { name: "Confirm & Translate" }).click();
  await expect(page.getByText("Grouping Review Required")).toHaveCount(1);

  const manual = page.getByRole("row").filter({ hasText: "Manual certificate" });
  await manual.getByRole("button", { name: "Confirm & Translate" }).click();
  await inspect.getByRole("button", { name: "Confirm grouping only" }).click();
  await expect(manual.getByText("not queued", { exact: true })).toBeVisible();
  await expect(manual.getByRole("button", { name: "Translate again / queue" })).toBeEnabled();
  expect(calls).toEqual([
    { documents: [{ id: "single", revision: 2 }], translation: "always" },
    { documents: [{ id: "bulk-a", revision: 2 }, { id: "bulk-b", revision: 2 }], translation: "always" },
    { documents: [{ id: "manual", revision: 2 }], translation: "none" },
  ]);
});
test("reviews highlighted text with the translated preview", async ({ page, context }) => {
  await context.addCookies([{ name: "ndi_session", value: "synthetic", url: "http://localhost:3000", httpOnly: true }]);
  const version = { id: "v1", version: 1, source_revision: 1, has_preview: true, review_status: "UNREVIEWED", review_notes: "" };
  let saved = false;
  let savedPreviewReady = false;
  let previewed: unknown;
  let edits: unknown;
  await page.route("**/api/v1/**", async route => {
    const path = new URL(route.request().url()).pathname;
    const reply = (json: unknown) => route.fulfill({ json });
    if (path.endsWith("/auth/me")) return reply({ username: "operator", display_name: "Operator", role: "admin" });
    if (path.endsWith("/translations")) return reply(saved ? [{
      ...version, id: "v2", version: 2, has_preview: savedPreviewReady,
      preview_pending: !savedPreviewReady,
    }, version] : [version]);
    if (path.endsWith("/highlights/preview")) {
      previewed = route.request().postDataJSON();
      return route.fulfill({ body: samplePdf(1), contentType: "application/pdf" });
    }
    if (path.endsWith("/highlights")) {
      if (route.request().method() === "POST") {
        edits = route.request().postDataJSON();
        saved = true;
        return reply({ id: "v2", version: 2 });
      }
      return reply(saved ? [] : [{ id: 0, text: "Synthetic Example", context: "Full name: Synthetic Example" }]);
    }
    if (path.endsWith("/preview") || path.endsWith("/source")) {
      return route.fulfill({ body: samplePdf(), contentType: "application/pdf" });
    }
    return reply([]);
  });

  await page.goto("/students/p1/review/d1");
  await page.getByRole("link", { name: "Review highlights" }).click();
  await expect(page).toHaveURL(/\/review\/d1\/highlights\/v1$/);
  await expect(page.getByRole("heading", { name: "Review highlights" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Human review" })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Original document" })).toHaveCount(0);
  await expect(page.getByRole("group", { name: "Preview layout" })).toHaveCount(0);
  await page.getByLabel("Highlighted text").fill("Confirmed Example");
  await page.getByRole("button", { name: "Confirm highlight" }).click();
  await expect(page.getByText("Preview updated")).toBeVisible();
  const translated = page.getByRole("region", { name: "Translated document" });
  const open = translated.getByRole("link", { name: "Open translated document PDF in new tab" });
  await expect(open).toHaveAttribute("href", /^blob:/);
  await expect(translated.getByText("Page 1 of 1")).toBeVisible();
  await expect(translated.getByRole("img")).toBeVisible();
  await expect(translated.getByRole("alert")).toHaveCount(0);
  expect(previewed).toEqual({ edits: [{ id: 0, text: "Confirmed Example", confirmed: true }] });
  await page.getByRole("button", { name: "Save as new version" }).click();
  await expect(page).toHaveURL(/\/review\/d1\/highlights\/v2$/);
  expect(edits).toEqual(previewed);
  await expect(page.getByText("Generating PDF preview…")).toBeVisible();
  await expect(page.getByRole("button", { name: "Retry preview" })).toHaveCount(0);
  savedPreviewReady = true;
  await expect(open).toHaveAttribute("href", "/api/v1/translations/v2/preview", { timeout: 10000 });
  await expect(translated.getByRole("img")).toBeVisible();
  await page.getByRole("link", { name: "Document review" }).click();
  await expect(page).toHaveURL(/\/review\/d1\/v2$/);
  await expect(page.getByLabel("Translation version")).toHaveValue("v2");
  await expect(page.getByRole("heading", { name: "Document review" })).toBeVisible();
});

for (const sample of ["citizenship", "land", "legacy inline oval", "oval with custom text bounds", "top-aligned citizenship field"]) {
  test(`edits and reopens a synthetic ${sample} DOCX in the browser`, async ({ page, context }) => {
    await page.setViewportSize({ width: 1460, height: 1020 });
    await context.addCookies([{ name: "ndi_session", value: "synthetic", url: "http://localhost:3000", httpOnly: true }]);
    let fixture = readFileSync(join(__dirname, "fixtures", `synthetic-${sample === "land" ? "land" : "citizenship"}.docx`));
    if (sample === "legacy inline oval" || sample === "oval with custom text bounds" || sample === "top-aligned citizenship field") {
      const parts = unzipSync(fixture);
      const xml = strFromU8(parts["word/document.xml"]);
      let edited: string;
      if (sample === "legacy inline oval") {
        edited = xml.replace(
          /<v:oval id="Shape1"[^>]*><v:textbox[^>]*>/,
          '<v:oval style="width:76pt;height:28pt;v-text-anchor:middle" strokecolor="#777777" strokeweight="0.75pt">'
          + '<v:fill color="#FFFFFF" opacity="0"/><v:stroke color="#777777"/>'
          + '<v:textbox inset="0,0,0,0" style="v-text-anchor:middle">',
        );
      } else if (sample === "oval with custom text bounds") {
        edited = xml.replace(/(<v:oval id="Shape1"[^>]*>)/, '$1<v:path textboxrect="5500,5500,16000,16000"/>');
      } else {
        // Layout produced by the API compatibility pass for a top-aligned field.
        edited = xml.replace(/<v:rect[^>]*><v:textbox[^>]*>[\s\S]*?<\/v:textbox>/g, shape => shape.includes("Synthetic Name")
          ? shape.replace("margin-left:", "left:").replace("margin-top:", "top:").replace("v-text-anchor:middle", "v-text-anchor:top")
          : shape);
      }
      parts["word/document.xml"] = strToU8(edited);
      fixture = Buffer.from(zipSync(parts));
    }
    const version = { id: "v1", version: 1, source_revision: 1, has_preview: false, review_status: "UNREVIEWED", review_notes: "" };
    let revised: Buffer | undefined;
    await page.route("**/api/v1/**", async route => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith("/auth/me")) return route.fulfill({ json: { username: "operator", display_name: "Operator", role: "admin" } });
      if (path.endsWith("/events")) return route.fulfill({ contentType: "text/event-stream", body: "data: []\n\n" });
      if (path.endsWith("/translations")) {
        return route.fulfill({ json: revised ? [{ ...version, id: "v2", version: 2 }, version] : [version] });
      }
      if (path.endsWith("/download")) {
        expect(new URL(request.url()).searchParams.get("for_edit")).toBe("true");
        return route.fulfill({
          body: path.includes("/v2/") ? revised! : fixture,
          contentType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        });
      }
      if (path.endsWith("/corrected-translation")) {
        const posted = request.postDataBuffer()!;
        const boundary = request.headers()["content-type"].split("boundary=")[1];
        const start = posted.indexOf("\r\n\r\n") + 4;
        const end = posted.indexOf(`\r\n--${boundary}`, start);
        expect(posted.subarray(end).toString()).toContain('name="base_version_id"\r\n\r\nv1');
        revised = posted.subarray(start, end);
        const xml = strFromU8(unzipSync(revised)["word/document.xml"]);
        expect(xml.match(/<w:txbxContent[ >]/g)).toHaveLength(4);
        expect(xml).toContain('w:val="yellow"');
        expect(xml).toContain("Coat of Arms");
        expect(xml).toMatch(/<w:pgSz(?=[^>]*w:w="12240")(?=[^>]*w:h="15840")/);
        if (sample === "land") {
          expect(xml).toContain('<w:gridSpan w:val="2"');
          expect(xml).toContain("<wp:posOffset>2235200</wp:posOffset>");
        } else {
          expect(xml).toContain("margin-left:176pt;margin-top:181pt;width:145pt");
        }
        return route.fulfill({ status: 201, json: { id: "v2", version: 2 } });
      }
      return route.fulfill({ json: [] });
    });

    await page.goto("/students/p1/review/d1");
    await page.getByRole("link", { name: "Full edit" }).click();
    await expect(page).toHaveURL(/\/edit\/v1$/);
    const legacy = sample === "legacy inline oval";
    const oval = page.locator(legacy ? ".legacy-emblem" : '[data-emblem-label="Coat of Arms"]');
    await expect(oval).toBeVisible({ timeout: 15000 });
    if (legacy) {
      const label = oval.getByText("Coat of Arms");
      await expect(label).toBeVisible();
      const geometry = await label.evaluate(element => {
        const shape = element.parentElement!.getBoundingClientRect();
        const range = document.createRange();
        range.selectNodeContents(element);
        const text = range.getBoundingClientRect();
        return {
          centered: Math.abs(text.x + text.width / 2 - (shape.x + shape.width / 2)) < 1,
          fits: text.width < shape.width && text.height < shape.height,
        };
      });
      expect(geometry).toEqual({ centered: true, fits: true });
    } else {
      await expect(oval.locator("svg").first()).toBeVisible();
      if (sample === "oval with custom text bounds") {
        await expect(oval).toHaveAttribute("data-emblem-from-model", "");
      }
      const paintedLabel = await oval.evaluate(element => getComputedStyle(element, "::after").content);
      expect(paintedLabel).toContain('"Coat of Arms"');
    }
    const name = page.getByText("Synthetic Name", { exact: true });
    await name.click();
    await page.keyboard.press("End");
    await page.keyboard.press("Control+Shift+ArrowLeft");
    await page.keyboard.type("Person");
    await expect(page.getByText("Synthetic Person", { exact: true })).toBeVisible();
    const address = page.getByText("Synthetic Address", { exact: true });
    await expect(address).toBeVisible();
    const bounds = await address.evaluate(element => {
      const rect = element.closest("[data-drawing-node-id]")!.getBoundingClientRect();
      return { x: rect.x + rect.width * .3, y: rect.y + 1 };
    });
    await page.mouse.click(bounds.x, bounds.y);
    await page.mouse.move(bounds.x, bounds.y);
    await page.mouse.down();
    await page.mouse.move(bounds.x + 28, bounds.y, { steps: 10 });
    await page.mouse.up();
    await page.getByRole("button", { name: "Save as new version" }).click();
    await expect(page).toHaveURL(/\/review\/d1\/v2$/);
    await expect(page.getByLabel("Translation version")).toHaveValue("v2");
    await page.getByRole("link", { name: "Full edit" }).click();
    await expect(page.getByText("Synthetic Person", { exact: true })).toBeVisible();
    await expect(oval).toBeVisible();
    await expect(page.getByText("Photo", { exact: true })).toBeVisible();
    if (sample === "land") await expect(page.getByText("Synthetic Plot Register", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Save as new version" })).toBeDisabled();
    await page.getByRole("button", { name: "Back to review" }).click();
    await expect(page.getByLabel("Translation version")).toHaveValue("v2");
  });
}
