"use client";
import { useEffect, useState } from "react";
import { api, blobUrl } from "@/lib/api";
import { toast } from "@/lib/hooks";

/** Authenticated image (attachments are never public URLs). */
export function PhotoThumb({ id, size = 56 }: { id: number; size?: number }) {
  const [url, setUrl] = useState<string | null>(null);
  const [big, setBig] = useState(false);
  useEffect(() => {
    let u: string | null = null;
    blobUrl(`/attachments/${id}`).then((x) => { u = x; setUrl(x); }).catch(() => setUrl(null));
    return () => { if (u) URL.revokeObjectURL(u); };
  }, [id]);
  if (!url) return <div className="shrink-0 rounded bg-slate-100" style={{ width: size, height: size }} />;
  return (
    <>
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={url} alt="Inspection evidence" onClick={() => setBig(true)} className="shrink-0 cursor-zoom-in rounded object-cover" style={{ width: size, height: size }} />
      {big && (
        <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/70 p-4" onClick={() => setBig(false)}>
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={url} alt="Inspection evidence" className="max-h-[90vh] max-w-[90vw] rounded-lg" />
        </div>
      )}
    </>
  );
}

export async function uploadPhoto(file: File): Promise<number | null> {
  if (file.size > 5 * 1024 * 1024) { toast("Photo must be 5 MB or smaller", "error"); return null; }
  if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) { toast("Only JPEG, PNG or WEBP photos", "error"); return null; }
  const fd = new FormData();
  fd.append("file", file);
  try {
    const r = await api<{ id: number }>("/attachments", { body: fd });
    return r.id;
  } catch (e) {
    toast(e instanceof Error ? e.message : "Upload failed", "error");
    return null;
  }
}
