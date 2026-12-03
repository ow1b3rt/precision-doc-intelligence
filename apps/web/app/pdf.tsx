"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "./ui";

export function Pdf({ url, label }: { url: string; label: string }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [page, setPage] = useState(1);
  const [count, setCount] = useState(1);
  const [zoom, setZoom] = useState(1);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let current = true;
    let dispose = () => {};
    async function render() {
      setError("");
      setLoading(true);
      const pdfjs = await import("pdfjs-dist");
      if (!current) return;
      pdfjs.GlobalWorkerOptions.workerSrc = new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url).toString();
      const task = pdfjs.getDocument({ url, enableXfa: false });
      dispose = () => { void task.destroy().catch(() => {}); };
      const pdf = await task.promise;
      if (!current || !canvas.current) return;
      setCount(pdf.numPages);
      const item = await pdf.getPage(Math.min(page, pdf.numPages));
      if (!current || !canvas.current) return;
      const viewport = item.getViewport({ scale: zoom });
      const target = canvas.current;
      target.width = viewport.width;
      target.height = viewport.height;
      const rendering = item.render({ canvas: target, viewport });
      dispose = () => { rendering.cancel(); void task.destroy().catch(() => {}); };
      await rendering.promise;
      if (current) setLoading(false);
    }
    void render().catch(() => { if (current) { setLoading(false); setError("Preview could not be rendered."); } });
    return () => { current = false; dispose(); };
  }, [url, page, zoom]);

  return <section className="stack" aria-label={label}>
    <div className="row"><Button disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</Button>
      <span>Page {page} of {count}</span><Button disabled={page >= count} onClick={() => setPage(page + 1)}>Next</Button>
      <label>Zoom<select value={zoom} onChange={event => setZoom(Number(event.target.value))}>
        {[.65, 1, 1.25, 1.5, 2].map(value => <option key={value} value={value}>{value * 100}%</option>)}
      </select></label></div>
    {loading && <p role="status">Loading preview…</p>}{error && <p role="alert" className="error">{error}</p>}
    <div className="pdf"><canvas ref={canvas} aria-label={`${label}, page ${page}`} /></div>
  </section>;
}
