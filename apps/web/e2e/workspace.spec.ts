import { expect, test } from "@playwright/test";

function samplePdf() {
  const stream = "BT /F1 20 Tf 20 100 Td (Synthetic preview) Tj ET";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 250 150] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    `<< /Length ${stream.length} >>\nstream\n${stream}\nendstream`,
  ];
  let data = "%PDF-1.4\n";
  const offsets = objects.map((object, index) => {
    const offset = data.length;
    data += `${index + 1} 0 obj\n${object}\nendobj\n`;
    return offset;
  });
  const xref = data.length;
  data += `xref\n0 6\n0000000000 65535 f \n${offsets.map(offset => String(offset).padStart(10, "0") + " 00000 n \n").join("")}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`;
  return Buffer.from(data);
}

test("private navigation and document workspace", async ({ page, context }) => {
  const person = { id: "test-person", full_name: "Synthetic Workspace", reference_code: "DEMO", created_at: "2026-01-01T00:00:00Z" };
  const document = { id: "demo-document", title: "Sample certificate", document_type: "citizenship", pages: [["sample-upload", 1]], grouping_status: "REVIEW_REQUIRED", revision: 1 };
  let people: (typeof person)[] = [];
  let documents: (typeof document)[] = [];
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
    if (path.endsWith("/translate")) return reply({ id: "translate" });
    if (path.endsWith("/translations")) return reply([{ id: "v1", version: 1, source_revision: 1, review_status: "UNREVIEWED", review_notes: "", has_preview: true }]);
    if (path.endsWith("/preview") || path.endsWith("/source")) return route.fulfill({ body: samplePdf(), contentType: "application/pdf" });
    if (path.endsWith("/review")) return reply({ id: "v1", review_status: "APPROVED" });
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
  await expect(page.getByText("review required")).toBeVisible();
  await page.getByRole("button", { name: "Edit grouping" }).click();
  await page.getByRole("checkbox", { name: document.title, exact: true }).check();
  await page.getByRole("button", { name: "Confirm grouping" }).click();
  await expect(page.getByText("confirmed", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Translate again / queue" }).click();
  await expect(page.getByText("Translation queued.")).toBeVisible();
  await page.getByRole("link", { name: "Preview and review" }).click();
  await expect(page.getByRole("heading", { name: "Document review" })).toBeVisible();
  await expect(page.locator("canvas").first()).toHaveAttribute("width", "250");
  await expect(page.locator("canvas").last()).toHaveAttribute("width", "250");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator(".review-original")).toBeVisible();
  await expect(page.locator(".review-translation")).toBeHidden();
  await page.getByRole("button", { name: "Translation", exact: true }).click();
  await expect(page.locator(".review-translation")).toBeVisible();
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.getByLabel("Review status", { exact: true }).selectOption("APPROVED");
  await page.getByRole("button", { name: "Save review" }).click();
  await expect(page.getByText("Review saved.")).toBeVisible();
  const download = page.waitForEvent("download");
  await page.getByRole("link", { name: "Download DOCX" }).click();
  expect((await download).suggestedFilename()).toBe("sample.docx");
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
