// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import type { ReactNode } from "react";
import { History, LoaderCircle, TriangleAlert } from "lucide-react";
import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { CREDIT_SECONDARY_ACTION_CLASS } from "./credit-visual";
import { cn } from "@/lib/utils";

export const CREDIT_RECORD_ROW_CLASS =
  "grid grid-cols-2 gap-x-4 gap-y-3 border-t border-border/70 p-3 transition-colors duration-[var(--duration-fast)] first:border-t-0 hover:bg-foreground/[0.035] motion-reduce:transition-none @[720px]:table-row @[720px]:first:border-t";

export function CreditRecordTable({ columns, label, children }: {
  columns: readonly { label: string; numeric?: boolean }[];
  label: string;
  children: ReactNode;
}) {
  return (
    <table role="table" aria-label={label} className="block w-full text-left text-sm @[720px]:table">
      <thead role="rowgroup" className="sr-only bg-foreground/5 text-xs text-muted-foreground @[720px]:not-sr-only @[720px]:table-header-group">
        <tr role="row">
          {columns.map((column) => (
            <th key={column.label} role="columnheader" scope="col"
              className={cn("px-3 py-3 font-medium", column.numeric && "text-right")}>
              {column.label}
            </th>
          ))}
        </tr>
      </thead>
      <tbody role="rowgroup" className="block @[720px]:table-row-group">{children}</tbody>
    </table>
  );
}

export function CreditRecordCell({ label, className, children, numeric, wide }: {
  label: string;
  className?: string;
  children: ReactNode;
  numeric?: boolean;
  wide?: boolean;
}) {
  return (
    <td role="cell" className={cn("block min-w-0 wrap-anywhere @[720px]:table-cell @[720px]:px-3 @[720px]:py-3",
      wide && "col-span-2", numeric && "tabular-nums @[720px]:text-right", className)}>
      <span className="mb-1 block text-xs font-normal text-muted-foreground @[720px]:hidden" aria-hidden="true">{label}</span>
      {children}
    </td>
  );
}

const statusColors = {
  success: "bg-success/12 text-success",
  warning: "bg-warning/12 text-warning",
  failed: "bg-destructive/12 text-destructive",
  neutral: "bg-foreground/8 text-muted-foreground",
} as const;

export function CreditRecordStatus({ tone = "neutral", children }: {
  tone?: keyof typeof statusColors;
  children: ReactNode;
}) {
  return (
    <span className={cn("inline-flex rounded-full px-2.5 py-1 text-xs font-medium", statusColors[tone])}>
      {children}
    </span>
  );
}

export function CreditDetailsState({ text, loading, onRetry }: {
  text: string;
  loading?: boolean;
  onRetry?: () => void;
}) {
  const { t } = useTranslation();
  const Icon = loading ? LoaderCircle : onRetry ? TriangleAlert : History;
  return (
    <div role={loading ? "status" : onRetry ? "alert" : undefined}
      className="flex min-h-32 flex-col items-center justify-center gap-2 p-5 text-center text-sm text-muted-foreground">
      <Icon className={cn("size-5", loading && "motion-safe:animate-spin")} aria-hidden="true" />
      <p>{text}</p>
      {onRetry && (
        <Button variant="ghost" className={CREDIT_SECONDARY_ACTION_CLASS} onClick={onRetry}>{t("credits.retry")}</Button>
      )}
    </div>
  );
}
