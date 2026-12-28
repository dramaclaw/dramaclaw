// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import type { ComponentProps } from "react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { DialogClose, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";

import styles from "./settings-surface.module.css";
import { SETTINGS_CONTROL_RADIUS } from "./settings-control-styles";

type SettingsDialogContentProps = Pick<ComponentProps<typeof DialogContent>, "children" | "className" | "finalFocus"> & {
  title: string;
  busy?: boolean;
};

export function SettingsDialogContent({
  title,
  busy = false,
  children,
  className,
  finalFocus,
}: SettingsDialogContentProps) {
  const { t } = useTranslation();

  return (
    <DialogContent
      showCloseButton={false}
      finalFocus={finalFocus}
      className={cn(
        styles.surface,
        "flex max-w-[calc(100%-2rem)] flex-col gap-0 overflow-hidden border border-border bg-background p-0 ring-0",
        className,
      )}
    >
      <DialogHeader className="flex-row items-center justify-between border-b border-border px-4 py-2 sm:px-5">
        <DialogTitle>{title}</DialogTitle>
        <DialogClose
          render={
            <Button
              variant="ghost"
              size="sm"
              className={cn(
                SETTINGS_CONTROL_RADIUS,
                "text-muted-foreground transition-colors duration-150 hover:bg-foreground/[0.08] hover:text-foreground motion-reduce:transition-none dark:hover:bg-foreground/[0.08]",
              )}
              disabled={busy}
            />
          }
        >
          {t("settings.close")}
        </DialogClose>
      </DialogHeader>
      {children}
    </DialogContent>
  );
}
