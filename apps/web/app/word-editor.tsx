"use client";

import { defaultFonts } from "@docx-editor.dev/fonts";
import type { Editor } from "@docx-editor.dev/core/contracts/editor";
import { DocxEditor, useDocxSource, type DocxEditorRef, type UnsupportedElement } from "@docx-editor.dev/react";
import "@docx-editor.dev/core/styles/editor.css";
import { useEffect, useRef, useState } from "react";
import { API, upload } from "./client";
import { Button } from "./ui";

const docxType = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
const sourceOptions = { fonts: defaultFonts, fetchOptions: { cache: "no-store" as const } };
const menu = { reportIssue: false as const };
const emblemLabel = "Coat of Arms";
const wordNamespace = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
const vmlNamespace = "urn:schemas-microsoft-com:vml";
type WordNode = NonNullable<UnsupportedElement["source"]>["children"][number];

function textInNode(node: WordNode): string {
  return node.kind === "textValue" ? node.value : node.children.map(textInNode).join("");
}

function isLegacyEmblem({ source }: UnsupportedElement): boolean {
  if (source?.namespaceUri !== wordNamespace || source.localName !== "pict") return false;
  const oval = source.children.find(node =>
    node.kind !== "textValue" && node.namespaceUri === vmlNamespace && node.localName === "oval");
  if (!oval || oval.kind === "textValue") return false;
  const textbox = oval.children.find(node =>
    node.kind !== "textValue" && node.namespaceUri === vmlNamespace && node.localName === "textbox");
  return !!textbox && textInNode(textbox).replace(/\s+/g, " ").trim() === emblemLabel;
}

function keepEmblemLabelsVisible(root: HTMLDivElement, getEditor: () => Editor | null | undefined) {
  let cachedDocument: ReturnType<Editor["getDocumentHandle"]> | undefined;
  let unpaintedLabels = new Set<string>();
  function labelsInModel() {
    const editor = getEditor();
    if (!editor) return unpaintedLabels;
    const handle = editor.getDocumentHandle();
    if (handle.loadId === cachedDocument?.loadId && handle.revision === cachedDocument.revision) {
      return unpaintedLabels;
    }
    cachedDocument = handle;
    unpaintedLabels = new Set();
    // Some VML ovals have a frame in the document model but paint no runs.
    for (const match of editor.findMatches(emblemLabel, { matchCase: true })) {
      if (match.scope?.kind === "frame" &&
        editor.getParagraphText(match.blockId)?.acceptedText.trim() === emblemLabel) {
        unpaintedLabels.add(match.scope.drawingNodeId);
      }
    }
    return unpaintedLabels;
  }

  function update() {
    let modelLabels: Set<string> | undefined;
    for (const drawing of root.querySelectorAll<HTMLElement>(".docx-drawing-textbox")) {
      const content = drawing.querySelector<HTMLElement>(":scope > .docx-drawing-textbox-content");
      const text = content?.textContent?.replace(/\s+/g, " ").trim();
      const drawingId = drawing.dataset.drawingNodeId;
      const fromModel = !!(content && !text && drawingId && (modelLabels ??= labelsInModel()).has(drawingId));
      drawing.toggleAttribute("data-emblem-from-model", fromModel);
      if (!content || (!fromModel && text !== emblemLabel) || content.querySelector("[data-highlight]")) {
        drawing.removeAttribute("data-emblem-label");
        continue;
      }
      const run = content.querySelector<HTMLElement>(".layout-run-text");
      drawing.dataset.emblemLabel = emblemLabel;
      drawing.style.setProperty("--emblem-font", run?.style.fontFamily || "serif");
      drawing.style.setProperty("--emblem-font-size", run?.style.fontSize || "1rem");
      drawing.style.setProperty("--emblem-color", run?.style.color || content.style.color || "currentColor");
    }
  }
  // The editor rebuilds its painted pages while loading, editing, and scrolling.
  const observer = new MutationObserver(update);
  observer.observe(root, { childList: true, characterData: true, subtree: true });
  update();
  return () => observer.disconnect();
}

export function WordEditor({ documentId, version, close }: {
  documentId: string;
  version: string;
  close: (saved?: string) => void;
}) {
  const editor = useRef<DocxEditorRef>(null);
  const surface = useRef<HTMLDivElement>(null);
  const { document, fonts, error: loadError } = useDocxSource(`${API}/translations/${version}/download?for_edit=true`, sourceOptions);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const saveInProgress = useRef(false);

  useEffect(() => {
    if (surface.current) return keepEmblemLabelsVisible(surface.current, () => editor.current?.getEditor());
  }, [loadError]);

  async function save() {
    if (saveInProgress.current || !dirty) return;
    saveInProgress.current = true;
    setSaving(true);
    setError("");
    try {
      const bytes = await editor.current?.save();
      if (!bytes) throw new Error("The editor could not save the document.");
      const form = new FormData();
      form.append("file", new Blob([bytes], { type: docxType }), "translation.docx");
      form.append("base_version_id", version);
      const result = await upload<{ id: string }>(`/documents/${documentId}/corrected-translation`, form, () => {});
      close(result.id);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The edited Word document could not be saved.");
    } finally {
      saveInProgress.current = false;
      setSaving(false);
    }
  }

  return <section className="stack document-review word-editor-screen">
    <header className="panel row between">
      <h1>Edit Word document</h1>
      <div className="row">
        <Button disabled={saving} onClick={() => {
          if (!dirty || window.confirm("Discard unsaved changes?")) close();
        }}>Back to review</Button>
        <Button variant="primary" disabled={!dirty || saving} onClick={() => void save()}>
          {saving ? "Saving…" : "Save as new version"}
        </Button>
      </div>
    </header>
    {(loadError || error) && <p className="panel error" role="alert">{loadError ? "The Word file could not be loaded." : error}</p>}
    {!loadError && <div ref={surface} className="word-editor" inert={saving} aria-busy={saving}>
      <DocxEditor ref={editor} document={document} fonts={fonts} mode="edit" title="Translation.docx"
        menu={menu} onChange={change => { if (!change.source) setDirty(true); }} onSave={() => void save()}
        onOpen={() => setError("Choose a translation version from Document review.")}>
        <DocxEditor.UnsupportedElement match={isLegacyEmblem}>
          {() => <div className="legacy-emblem"><span>{emblemLabel}</span></div>}
        </DocxEditor.UnsupportedElement>
      </DocxEditor>
    </div>}
  </section>;
}
