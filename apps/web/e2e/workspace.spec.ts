import { expect, test } from "@playwright/test";
import type { DocumentRow, ProfileFact } from "../app/client";

function samplePdf() {
  const stream = "BT /F1 20 Tf 20 100 Td (Synthetic preview) Tj ET";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>",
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
      return reply({ username: "operator", role: "operator", display_name: "Demo Operator" });
    }
    if (path === "/auth/me") return reply({ username: "operator", role: "operator", display_name: "Demo Operator" });
    if (path === "/auth/logout") { await context.clearCookies(); return reply({ signed_out: true }); }
    if (path === "/people" && post) { people = [person]; return reply(person); }
    if (path === "/people") return reply(people);
    if (path === "/people/test-person") return reply(person);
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

  await page.getByRole("button", { name: "New person" }).click();
  await page.getByLabel("Full name").fill(person.full_name);
  await page.getByLabel("Reference code").fill(person.reference_code);
  await page.getByRole("button", { name: "Create workspace" }).click();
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
  await expect(page.getByRole("link", { name: "Review profile evidence" })).toHaveAttribute("href", `/people/${person.id}/knowledge-base`);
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
    if (path === "/auth/me") return route.fulfill({ json: { username: "operator", role: "operator", display_name: "Demo" } });
    if (path === `/people/${person.id}`) return route.fulfill({ json: person });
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
  await page.goto(`/people/${person.id}`);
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
  await expect(individual.getByText("approved", { exact: true })).toBeVisible();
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
