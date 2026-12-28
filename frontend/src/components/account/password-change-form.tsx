// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useEffect, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";

import { SETTINGS_ACTION_CLASS, SETTINGS_CONTROL_RADIUS } from "@/components/settings/settings-control-styles";
import { Button } from "@/components/ui/button";
import {
  DialogFooter,
  DialogHeader,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

const MIN_PASSWORD_LENGTH = 8;

type PasswordErrorBody = {
  detail?: string | { code?: string; message?: string };
};

export function PasswordChangeForm({
  onOpenChange,
  onBusyChange,
  onPasswordChanged,
  passwordConfigured = true,
}: {
  onOpenChange: (open: boolean) => void;
  onBusyChange?: (busy: boolean) => void;
  onPasswordChanged: () => void;
  passwordConfigured?: boolean;
}) {
  const { t } = useTranslation();
  const requirementsId = useId();
  const confirmationErrorId = useId();
  const passwordRequirement = t(passwordConfigured
    ? "header.account.passwordDialog.requirement"
    : "header.account.passwordDialog.initializeRequirement");
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    onBusyChange?.(saving);
    return () => onBusyChange?.(false);
  }, [onBusyChange, saving]);

  const mismatch = confirmPassword.length > 0 && newPassword !== confirmPassword;
  const unchanged =
    passwordConfigured && newPassword.length > 0 && newPassword === currentPassword;
  const submitDisabled =
    saving ||
    (passwordConfigured && currentPassword.length === 0) ||
    newPassword.length < MIN_PASSWORD_LENGTH ||
    confirmPassword.length === 0 ||
    mismatch ||
    unchanged;

  const resetSecrets = () => {
    setCurrentPassword("");
    setNewPassword("");
    setConfirmPassword("");
    setSaving(false);
    setError(null);
  };

  const handleOpenChange = (nextOpen: boolean) => {
    if (saving) return;
    onOpenChange(nextOpen);
    if (!nextOpen) resetSecrets();
  };

  const finishPasswordChange = (partial: boolean) => {
    onOpenChange(false);
    resetSecrets();
    if (partial) {
      toast.warning(
        t(
          passwordConfigured
            ? "header.account.passwordDialog.partialSuccess"
            : "header.account.passwordDialog.initializePartialSuccess",
        ),
      );
    } else {
      toast.success(
        t(
          passwordConfigured
            ? "header.account.passwordDialog.success"
            : "header.account.passwordDialog.initializeSuccess",
        ),
      );
    }
    onPasswordChanged();
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (submitDisabled) return;
    setSaving(true);
    setError(null);
    try {
      const response = await fetch(
        passwordConfigured
          ? "/api/v1/account/password"
          : "/api/v1/account/password/initialize",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "include",
          body: JSON.stringify(
            passwordConfigured
              ? { current_password: currentPassword, new_password: newPassword }
              : { new_password: newPassword },
          ),
        },
      );
      const body = (await response.json().catch(() => ({}))) as PasswordErrorBody;
      const detail = body.detail;
      const code = typeof detail === "object" ? detail.code : undefined;
      if (
        response.status === 503 &&
        (code === "PASSWORD_CHANGED_CACHE_PARTIAL" ||
          code === "PASSWORD_INITIALIZED_CACHE_PARTIAL")
      ) {
        finishPasswordChange(true);
        return;
      }
      if (!response.ok) {
        setError(
          response.status === 401 && passwordConfigured
            ? t("header.account.passwordDialog.currentIncorrect")
            : response.status === 409 && !passwordConfigured
              ? t("header.account.passwordDialog.initializeExpired")
              : t("header.account.passwordDialog.error"),
        );
        setSaving(false);
        return;
      }
      finishPasswordChange(false);
    } catch {
      setError(t("header.account.passwordDialog.error"));
      setSaving(false);
    }
  };

  return (
    <>
      <DialogHeader className="px-5 pb-3 pt-5">
        <h2 className="font-heading text-sm font-medium">
          {t(
            passwordConfigured
              ? "header.account.passwordDialog.title"
              : "header.account.passwordDialog.initializeTitle",
          )}
        </h2>
        <p className="text-xs leading-5 text-muted-foreground">
          {t(
            passwordConfigured
              ? "header.account.passwordDialog.description"
              : "header.account.passwordDialog.initializeDescription",
          )}
        </p>
      </DialogHeader>

      <form onSubmit={handleSubmit}>
        <div className="grid gap-5 px-5 pt-1 pb-6">
          {passwordConfigured ? (
            <PasswordField
              autoComplete="current-password"
              label={t("header.account.passwordDialog.current")}
              value={currentPassword}
              onChange={setCurrentPassword}
            />
          ) : null}
          <PasswordField
            autoComplete="new-password"
            label={t("header.account.passwordDialog.new")}
            describedBy={requirementsId}
            placeholder={passwordRequirement}
            value={newPassword}
            onChange={setNewPassword}
          />
          <p id={requirementsId} className="sr-only">{passwordRequirement}</p>
          {unchanged && !mismatch ? (
            <p className="text-xs text-destructive" role="alert">
              {t("header.account.passwordDialog.unchanged")}
            </p>
          ) : null}
          <PasswordField
            autoComplete="new-password"
            label={t("header.account.passwordDialog.confirm")}
            describedBy={mismatch ? confirmationErrorId : undefined}
            invalid={mismatch}
            value={confirmPassword}
            onChange={setConfirmPassword}
          />

          {mismatch ? (
            <p id={confirmationErrorId} className="text-xs text-destructive" role="alert">
              {t("header.account.passwordDialog.mismatch")}
            </p>
          ) : error && !unchanged ? (
            <p className="text-xs text-destructive" role="alert">
              {error}
            </p>
          ) : null}
        </div>

        <DialogFooter className="px-5 pb-4 pt-0">
          <Button
            type="button"
            variant="outline"
            size="lg"
            className={SETTINGS_ACTION_CLASS}
            onClick={() => handleOpenChange(false)}
            disabled={saving}
          >
            {t("common.cancel")}
          </Button>
          <Button type="submit" size="lg" className={SETTINGS_ACTION_CLASS} disabled={submitDisabled}>
            {saving ? <Loader2 className="size-4 animate-spin" /> : null}
            {saving
              ? t("header.account.passwordDialog.saving")
              : t(
                  passwordConfigured
                    ? "header.account.passwordDialog.submit"
                    : "header.account.passwordDialog.initializeSubmit",
                )}
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}

function PasswordField({
  autoComplete,
  describedBy,
  invalid,
  label,
  onChange,
  placeholder,
  value,
}: {
  autoComplete: "current-password" | "new-password";
  describedBy?: string;
  invalid?: boolean;
  label: string;
  placeholder?: string;
  onChange: (value: string) => void;
  value: string;
}) {
  return (
    <label className="grid gap-2 text-sm">
      <span>{label}</span>
      <Input
        type="password"
        className={SETTINGS_CONTROL_RADIUS}
        autoComplete={autoComplete}
        aria-label={label}
        aria-describedby={describedBy}
        aria-invalid={invalid || undefined}
        placeholder={placeholder}
        value={value}
        onChange={(event) => onChange(event.currentTarget.value)}
      />
    </label>
  );
}
