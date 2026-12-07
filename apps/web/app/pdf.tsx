"use client";

import { ChevronLeft, ChevronRight, ExternalLink } from "lucide-react";
import type { PDFDocumentLoadingTask, PDFDocumentProxy, RenderTask } from "pdfjs-dist";
import { useEffect, useRef, useState } from "react";
import { Button } from "./ui";

const zoomLevels = [75, 100, 125, 150, 200];

export function Pdf({ url, label, blob }: { url: string; label: string; blob?: Blob }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const frame = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [pdf, setPdf] = useState<PDFDocumentProxy>();
  const [page, setPage] = useState(1);
  const [zoom, setZoom] = useState("page");
  const [loadFailed, setLoadFailed] = useState(false);
  const [renderFailed, setRenderFailed] = useState(false);
  const [renderedPage, setRenderedPage] = useState(0);

  useEffect(() => {
    const container = frame.current;
    if (!container) return;
    const resize = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      if (width && height) setSize({ width, height });
    });
    resize.observe(container);
    return () => resize.disconnect();
  }, []);

  useEffect(() => {
    let active = true;
    let task: PDFDocumentLoadingTask | undefined;
    setLoadFailed(false);
    setRenderFailed(false);
    setPdf(undefined);
    setRenderedPage(0);
    async function open() {
      const pdfjs = await import("pdfjs-dist");
      const data = await blob?.arrayBuffer();
      if (!active) return;
      pdfjs.GlobalWorkerOptions.workerSrc = new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url).toString();
      task = pdfjs.getDocument({ ...(data ? { data } : { url }), enableXfa: false });
      const document = await task.promise;
      if (active) {
        setPage(previous => Math.min(previous, document.numPages));
        setPdf(document);
      }
    }
    void open().catch(() => { if (active) setLoadFailed(true); });
    return () => {
      active = false;
      void task?.destroy().catch(() => {});
    };
  }, [url, blob]);

  const width = zoom === "page" || zoom === "width" ? size.width : 1;
  const height = zoom === "page" ? size.height : 1;
  useEffect(() => {
    const target = canvas.current;
    if (!pdf || !target || !width || !height) return;
    let active = true;
    let rendering: RenderTask | undefined;
    async function paint(document: PDFDocumentProxy, target: HTMLCanvasElement) {
      const item = await document.getPage(page);
      if (!active) return;
      const base = item.getViewport({ scale: 1 });
      const fitWidth = width / base.width;
      const scale = zoom === "page" ? Math.min(fitWidth, height / base.height) : zoom === "width" ? fitWidth : Number(zoom) / 100;
      const viewport = item.getViewport({ scale });
      const density = Math.min(window.devicePixelRatio || 1, 2, Math.sqrt(12_000_000 / (viewport.width * viewport.height)));
      target.width = Math.ceil(viewport.width * density);
      target.height = Math.ceil(viewport.height * density);
      target.style.width = `${viewport.width}px`;
      target.style.height = `${viewport.height}px`;
      rendering = item.render({ canvas: target, viewport, transform: [density, 0, 0, density, 0, 0] });
      await rendering.promise;
      if (active) {
        setRenderFailed(false);
        setRenderedPage(page);
      }
    }
    void paint(pdf, target).catch(() => { if (active) setRenderFailed(true); });
    return () => { active = false; rendering?.cancel(); };
  }, [pdf, page, zoom, width, height]);

  function goTo(next: number) {
    frame.current?.scrollTo(0, 0);
    setPage(next);
  }

  const ready = renderedPage === page && !loadFailed && !renderFailed;
  return <section className="pdf-viewer" aria-label={label}>
    <div className="pdf-controls row between">
      <div className="row" role="group" aria-label="Page navigation">
        <Button type="button" aria-label="Previous page" disabled={page <= 1} onClick={() => goTo(page - 1)}><ChevronLeft size={18} aria-hidden="true" /></Button>
        <span className="pdf-page-number" aria-live="polite">{pdf ? `Page ${page} of ${pdf.numPages}` : "Page —"}</span>
        <Button type="button" aria-label="Next page" disabled={!pdf || page >= pdf.numPages} onClick={() => goTo(page + 1)}><ChevronRight size={18} aria-hidden="true" /></Button>
      </div>
      <div className="row">
        <select aria-label="Zoom" value={zoom} onChange={event => setZoom(event.target.value)}>
          <option value="page">Fit page</option><option value="width">Fit width</option>
          {zoomLevels.map(value => <option key={value} value={value}>{value}%</option>)}
        </select>
        <Button asChild variant="ghost"><a href={url} target="_blank" rel="noopener noreferrer" aria-label={`Open ${label.toLowerCase()} PDF in new tab`}><ExternalLink size={16} aria-hidden="true" /> Open PDF</a></Button>
      </div>
    </div>
    <div className="pdf" ref={frame} role="group" aria-label={`${label} preview`} tabIndex={0}>
      {(loadFailed || renderFailed) ? <p role="alert" className="error">Preview could not be rendered. Try opening the PDF in a new tab.</p>
        : !ready && <p role="status" className="muted">Loading preview…</p>}
      <canvas ref={canvas} hidden={!ready} role="img" aria-label={`${label}, page ${page}`} />
    </div>
  </section>;
}
