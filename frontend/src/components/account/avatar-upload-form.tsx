// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ImagePlus, Loader2, Upload } from "lucide-react";
import { SETTINGS_ACTION_CLASS } from "@/components/settings/settings-control-styles";
import { Button } from "@/components/ui/button";
import { useAuthStore } from "@/stores/auth-store";
import {
  DialogFooter,
  DialogHeader,
} from "@/components/ui/dialog";

export function AvatarUploadForm({
  avatarInitial,
  displayName,
  onOpenChange,
  onBusyChange,
}: {
  avatarInitial: string;
  displayName: string;
  onOpenChange: (open: boolean) => void;
  onBusyChange?: (busy: boolean) => void;
}) {
  const { t } = useTranslation();
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    onBusyChange?.(saving);
    return () => onBusyChange?.(false);
  }, [onBusyChange, saving]);
  const currentAvatarUrl = useAuthStore((s) => s.avatarUrl);
  const setAvatarUrl = useAuthStore((s) => s.setAvatarUrl);

  useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  const handleFile = (file: File | undefined) => {
    if (saving || !file?.type.startsWith("image/")) return;

    setError(null);
    setSelectedFile(file);
    setPreviewUrl(URL.createObjectURL(file));
  };

  const resetState = () => {
    setPreviewUrl(null);
    setSelectedFile(null);
    setSaving(false);
    setError(null);
    if (inputRef.current) inputRef.current.value = "";
  };

  const handleOpenChange = (nextOpen: boolean) => {
    if (saving) return;
    onOpenChange(nextOpen);
    if (!nextOpen) resetState();
  };

  const handleSave = async () => {
    if (!selectedFile || saving) return;
    setSaving(true);
    setError(null);
    try {
      const form = new FormData();
      form.append("file", selectedFile);
      const res = await fetch("/api/v1/account/avatar", {
        method: "POST",
        credentials: "include",
        body: form,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || t("header.account.avatarDialog.error"));
      }
      const body = await res.json();
      setAvatarUrl(body.data?.avatar_url ?? null);
      onOpenChange(false);
      resetState();
    } catch (e) {
      setError(e instanceof Error ? e.message : t("header.account.avatarDialog.error"));
      setSaving(false);
    }
  };

  return (
    <>
      <DialogHeader className="px-5 pb-3 pt-5">
        <h2 className="font-heading text-sm font-medium text-foreground">
          {t("header.account.avatarDialog.title")}
        </h2>
        <p className="text-xs leading-5 text-muted-foreground">
          {t("header.account.avatarDialog.description")}
        </p>
      </DialogHeader>

      <div className="px-5 pb-5">
        <div className="flex items-center justify-center gap-3 rounded-[14px] border border-border bg-muted/20 px-4 py-3">
          <div className="flex size-20 shrink-0 items-center justify-center overflow-hidden rounded-full border border-border bg-muted text-xl font-normal text-foreground/72">
            {previewUrl ? (
              <img
                src={previewUrl}
                alt=""
                className="size-full object-cover"
              />
            ) : currentAvatarUrl ? (
              <img
                src={currentAvatarUrl}
                alt=""
                className="size-full object-cover"
              />
            ) : (
              avatarInitial
            )}
          </div>
          <div className="min-w-0">
            <p className="truncate text-[14px] font-medium text-foreground">
              {displayName}
            </p>
            <p className="mt-1 text-xs text-muted-foreground">
              {t(previewUrl
                ? "header.account.avatarDialog.pendingPreview"
                : currentAvatarUrl
                  ? "header.account.avatarDialog.currentImage"
                  : "header.account.avatarDialog.previewHint")}
            </p>
            {selectedFile && <p className="mt-1 break-all text-xs text-muted-foreground">{selectedFile.name}</p>}
          </div>
        </div>

        <button
          type="button"
          className="mt-3 flex h-[96px] w-full flex-col items-center justify-center rounded-[14px] border border-border bg-muted/30 text-center transition-colors duration-150 hover:border-primary/40 hover:bg-muted/50 focus-visible:outline-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-60"
          disabled={saving}
          onClick={() => inputRef.current?.click()}
        >
          {previewUrl ? (
            <Upload className="size-5 text-foreground" />
          ) : (
            <ImagePlus className="size-5 text-foreground" />
          )}
          <span className="mt-2 text-[13px] font-medium text-foreground">
            {previewUrl
              ? t("header.account.avatarDialog.replace")
              : t("header.account.avatarDialog.choose")}
          </span>
          <span className="mt-1 text-[11px] text-muted-foreground">
            {t("header.account.avatarDialog.fileHint")}
          </span>
        </button>
        {error && <p role="alert" className="mt-2 text-xs text-destructive">{error}</p>}
        <input
          ref={inputRef}
          type="file"
          accept="image/png,image/jpeg,image/webp,image/gif"
          disabled={saving}
          className="hidden"
          onChange={(event) => handleFile(event.currentTarget.files?.[0])}
        />
      </div>

      <DialogFooter className="px-5 pb-4 pt-0">
        <Button
          type="button"
          variant="outline"
          size="lg"
          className={SETTINGS_ACTION_CLASS}
          disabled={saving}
          onClick={() => handleOpenChange(false)}
        >
          {t("common.cancel")}
        </Button>
        <Button
          type="button"
          size="lg"
          disabled={!selectedFile || saving}
          onClick={handleSave}
          className={SETTINGS_ACTION_CLASS}
        >
          {saving && <Loader2 className="size-4 animate-spin" />}
          {saving
            ? t("header.account.avatarDialog.saving")
            : t("header.account.avatarDialog.save")}
        </Button>
      </DialogFooter>
    </>
  );
}
