// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import type { ComponentProps, ReactNode } from "react";
import { cn } from "@/lib/utils";

export const pricingCatalogCardClass = "py-5 hover:border-white/20 hover:shadow-[0_8px_20px_rgb(0_0_0_/_18%)] motion-safe:transition-[border-color,box-shadow] motion-safe:duration-150";
export const pricingCatalogActionClass = "h-11 w-full rounded-[8px] bg-white/9 px-3 text-[13px] text-white/90 hover:bg-white/15 sm:h-9";

export function PricingCard({
  name,
  description,
  badge,
  tone,
  className,
  children,
}: {
  name: string;
  description: string;
  badge?: string;
  tone?: "primary" | "warm";
  className?: string;
  children: ReactNode;
}) {
  return (
    <article
      aria-label={name}
      className={cn(
        "flex min-w-0 flex-col rounded-lg border border-white/10 bg-white/[0.035] p-4",
        tone === "primary" && "border-primary/35 bg-[linear-gradient(180deg,color-mix(in_oklab,var(--primary)_13%,#15161d),#15161d_65%)]",
        tone === "warm" && "border-warning/35 bg-[linear-gradient(180deg,color-mix(in_oklab,var(--warning)_13%,#15161d),#15161d_65%)]",
        className,
      )}
    >
      <header className="min-h-14">
        <div className="flex min-h-7 items-start justify-between gap-3">
          <h3 className="min-w-0 flex-1 line-clamp-2 text-lg font-semibold leading-7">
            {name}
          </h3>
          {badge && (
            <span className={cn("max-w-[45%] shrink-0 truncate whitespace-nowrap rounded-full bg-primary/15 px-2 py-1 text-[10px] font-medium text-primary",
              tone === "warm" && "bg-warning/15 text-warning")}>
              {badge}
            </span>
          )}
        </div>
        <p className="mt-1 line-clamp-2 text-xs leading-5 text-white/65">
          {description}
        </p>
      </header>
      {children}
    </article>
  );
}

export function PricingCardPrice({
  children,
  unit,
  caption,
  className,
}: {
  children: ReactNode;
  unit?: ReactNode;
  caption: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("mt-3", className)}>
      <div className="flex flex-wrap items-baseline gap-x-1 tabular-nums">
        <span className="text-3xl font-semibold">{children}</span>
        {unit && <span className="text-xs text-white/65">{unit}</span>}
      </div>
      <p className="mt-1 min-h-4 text-xs text-white/65">{caption}</p>
    </div>
  );
}

export function PricingCardDetails({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <dl className={cn("mt-3 space-y-2 rounded-md bg-white/5 p-3 text-sm", className)}>
      {children}
    </dl>
  );
}

export function PricingCardNote({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p className={cn("mt-3 pb-3 text-xs leading-4 text-white/70", className)}>
      {children}
    </p>
  );
}

export function PricingCardAction({
  className,
  ...props
}: ComponentProps<"button">) {
  return (
    <button
      type="button"
      {...props}
      className={cn(
        "mt-auto inline-flex h-10 shrink-0 items-center justify-center rounded-md bg-white px-4 text-sm font-semibold text-black transition-colors hover:bg-white/88 disabled:cursor-not-allowed disabled:bg-white/8 disabled:text-white/30",
        className,
      )}
    />
  );
}
