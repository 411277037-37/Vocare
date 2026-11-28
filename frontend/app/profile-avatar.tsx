"use client";

import { useEffect, useRef, useState } from "react";
import { Camera, ImagePlus, Trash2 } from "lucide-react";
import { ProfileAvatarCrop } from "./profile-avatar-crop";
import type { ApiSession } from "./vocare-api";
import { VoCareApiError, vocareApi } from "./vocare-api";

export type ProfileAvatarSource =
  | { kind: "self" }
  | { kind: "family"; seniorId: number; familyMemberId: number }
  | { kind: "senior"; seniorId: number };

const AVATAR_EVENT = "vocare-avatar-updated";
const allowedTypes = new Set(["image/jpeg", "image/png", "image/webp"]);
const MAX_AVATAR_MIB = 8;
const MAX_AVATAR_BYTES = MAX_AVATAR_MIB * 1024 * 1024;

function sourceKey(session: ApiSession, source: ProfileAvatarSource) {
  if (source.kind === "self") return `self:${session.role}:${session.profileId}`;
  if (source.kind === "family") return `family:${source.seniorId}:${source.familyMemberId}`;
  return `senior:${source.seniorId}`;
}

function notifyAvatarChanged(key: string) {
  window.dispatchEvent(new CustomEvent(AVATAR_EVENT, { detail: key }));
}

export function ProfileAvatar({
  session,
  name,
  source,
  hasAvatar = true,
  className = "",
  decorative = true,
}: {
  session: ApiSession;
  name: string;
  source: ProfileAvatarSource;
  hasAvatar?: boolean;
  className?: string;
  decorative?: boolean;
}) {
  const [imageUrl, setImageUrl] = useState("");
  const sessionRef = useRef(session);
  const objectUrlRef = useRef("");
  const generation = useRef(0);
  const seniorId = source.kind === "family" || source.kind === "senior" ? source.seniorId : 0;
  const familyMemberId = source.kind === "family" ? source.familyMemberId : 0;
  const key = sourceKey(session, source);
  useEffect(() => { sessionRef.current = session; }, [session]);
  const initial = Array.from(name.trim())[0] ?? "家";

  useEffect(() => {
    let active = true;
    const clear = () => {
      if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = "";
      setImageUrl("");
    };
    const load = async () => {
      const current = ++generation.current;
      clear();
      if (!hasAvatar) return;
      try {
        const client = sessionRef.current;
        const blob = source.kind === "self"
          ? await vocareApi.fetchMyAvatar(client)
          : source.kind === "family"
            ? await vocareApi.fetchFamilyAvatar(client, seniorId, familyMemberId)
            : await vocareApi.fetchSeniorAvatar(client, seniorId);
        if (!active || current !== generation.current) return;
        if (!allowedTypes.has(blob.type)) return;
        const url = URL.createObjectURL(blob);
        if (!active || current !== generation.current) {
          URL.revokeObjectURL(url);
          return;
        }
        objectUrlRef.current = url;
        setImageUrl(url);
      } catch (error) {
        if (error instanceof VoCareApiError && [401, 403, 404].includes(error.status)) return;
      }
    };
    void load();
    const changed = (event: Event) => {
      if ((event as CustomEvent<string>).detail === key) void load();
    };
    window.addEventListener(AVATAR_EVENT, changed);
    return () => {
      active = false;
      window.removeEventListener(AVATAR_EVENT, changed);
      if (objectUrlRef.current) URL.revokeObjectURL(objectUrlRef.current);
      objectUrlRef.current = "";
    };
  }, [familyMemberId, hasAvatar, key, seniorId, source.kind]);

  return <span className={`profile-avatar ${className}`.trim()} data-avatar-fallback={!imageUrl}>
    {imageUrl
      ? <img src={imageUrl} alt={decorative ? "" : `${name}的頭貼`} />
      : <span aria-hidden="true">{initial}</span>}
  </span>;
}

/** `variant="face"`: the avatar itself is the button (used at the top of the senior account menu). */
export function ProfileAvatarEditor({ session, name, variant = "row" }: { session: ApiSession; name: string; variant?: "row" | "face" }) {
  const [open, setOpen] = useState(false);
  const [hasAvatar, setHasAvatar] = useState(false);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [cropFile, setCropFile] = useState<File | null>(null);
  const generation = useRef(0);
  const sessionRef = useRef(session);
  const lock = useRef(false);
  const mounted = useRef(true);
  const key = sourceKey(session, { kind: "self" });
  useEffect(() => { sessionRef.current = session; }, [session]);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!open) return;
    let active = true;
    const current = ++generation.current;
    void vocareApi.myAvatar(sessionRef.current)
      .then(result => {
        if (active && current === generation.current) setHasAvatar(result.has_avatar);
      })
      .catch(error => {
        if (active && current === generation.current) setNotice(error instanceof Error ? error.message : "暫時無法載入頭貼設定");
      })
      .finally(() => {
        if (active && current === generation.current) setLoading(false);
      });
    return () => { active = false; };
  }, [key, open]);

  function toggleOpen() {
    const next = !open;
    if (next) {
      setLoading(true);
      setNotice("");
    }
    setOpen(next);
  }

  function choosePhoto(file: File | null) {
    if (!file || lock.current) return;
    setNotice("");
    if (!allowedTypes.has(file.type)) {
      setNotice("僅支援 JPEG、PNG 或 WebP 圖片。");
      return;
    }
    if (file.size > MAX_AVATAR_BYTES) {
      setNotice(`頭貼圖片不可超過 ${MAX_AVATAR_MIB} MiB。`);
      return;
    }
    setCropFile(file);
  }

  function cancelCrop() {
    if (lock.current) return;
    setCropFile(null);
    setNotice("");
  }

  async function upload(render: () => Promise<Blob>) {
    if (lock.current) return;
    lock.current = true;
    setBusy(true);
    setNotice("");
    const current = generation.current;
    const client = sessionRef.current;
    try {
      const croppedPhoto = await render();
      if (!mounted.current || current !== generation.current) return;
      await vocareApi.uploadMyAvatar(client, croppedPhoto);
      if (!mounted.current || current !== generation.current) return;
      setHasAvatar(true);
      setCropFile(null);
      notifyAvatarChanged(key);
    } catch (error) {
      if (mounted.current && current === generation.current) setNotice(error instanceof Error ? error.message : "頭貼上傳失敗，請再試一次。");
    } finally {
      lock.current = false;
      if (mounted.current && current === generation.current) setBusy(false);
    }
  }

  async function remove() {
    if (!hasAvatar || lock.current) return;
    lock.current = true;
    setBusy(true);
    setNotice("");
    const current = generation.current;
    try {
      await vocareApi.deleteMyAvatar(sessionRef.current);
      if (!mounted.current || current !== generation.current) return;
      setHasAvatar(false);
      setNotice("已移除頭貼。");
      notifyAvatarChanged(key);
    } catch (error) {
      if (mounted.current && current === generation.current) setNotice(error instanceof Error ? error.message : "暫時無法移除頭貼。");
    } finally {
      lock.current = false;
      if (mounted.current && current === generation.current) setBusy(false);
    }
  }

  return <section className={`profile-avatar-settings${variant === "face" ? " is-face" : ""}`} aria-label="我的頭貼">
    {variant === "face"
      ? <button type="button" className="profile-avatar-settings-face" aria-expanded={open} aria-label="我的頭貼：上傳、更換或移除個人照片" title="點頭像換照片" onClick={toggleOpen}>
        <ProfileAvatar session={session} name={name} source={{ kind: "self" }} hasAvatar={open ? hasAvatar : true} />
        <span className="profile-avatar-settings-badge" aria-hidden="true"><Camera /></span>
      </button>
      : <button type="button" className="profile-avatar-settings-toggle" aria-expanded={open} onClick={toggleOpen}>
        <ProfileAvatar session={session} name={name} source={{ kind: "self" }} hasAvatar={open && hasAvatar} />
        <span><strong>我的頭貼</strong><small>上傳、更換或移除個人照片</small></span>
      </button>}
    {open && <div className="profile-avatar-settings-panel">
      {variant === "row" && <p>支援 JPEG、PNG、WebP，最大 {MAX_AVATAR_MIB} MiB。系統會重新處理圖片並移除相片中繼資料。</p>}
      <label className="profile-avatar-upload">
        {variant === "face" && <ImagePlus aria-hidden="true" />}<span>{hasAvatar ? "更換照片" : "選擇照片"}</span>
        <input type="file" accept="image/jpeg,image/png,image/webp" disabled={busy || loading} onChange={event => {
          const file = event.currentTarget.files?.[0] ?? null;
          event.currentTarget.value = "";
          choosePhoto(file);
        }} />
      </label>
      <button type="button" className="profile-avatar-remove" disabled={!hasAvatar || busy || loading} onClick={() => void remove()}>{variant === "face" && <Trash2 aria-hidden="true" />}移除照片</button>
      <p className="profile-avatar-notice" role={notice.includes("失敗") || notice.includes("無法") || notice.includes("僅支援") || notice.includes("不可超過") ? "alert" : "status"} aria-live="polite">{loading ? "正在載入頭貼設定…" : busy ? "正在處理頭貼…" : cropFile ? "" : notice}</p>
    </div>}
    {cropFile && <ProfileAvatarCrop file={cropFile} busy={busy} saveError={notice} onCancel={cancelCrop} onSave={upload} />}
  </section>;
}
