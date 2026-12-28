// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  type CreditSummary, type CreditTransactionCategory, useCreditFilterOptions, useCreditTransactions,
} from "@/lib/queries/credits";
import { cn } from "@/lib/utils";
import { CREDIT_PANEL_CLASS, CREDIT_SECONDARY_ACTION_CLASS } from "./credit-visual";
import { CREDIT_RECORD_ROW_CLASS, CreditDetailsState, CreditRecordCell, CreditRecordStatus, CreditRecordTable } from "./CreditDetailsUI";
import interactionStyles from "./CreditInteraction.module.css";

const TRANSACTION_SOURCE_COPY = new Map<string, [string, string]>([
  ["initial_credit", ["initialGrant", "accountInitialized"]],
  ["legacy_initial_credit", ["initialGrant", "accountInitialized"]],
  ["subscription_grant", ["subscriptionGrant", "subscriptionReceived"]],
  ["subscription_org_grant", ["subscriptionGrant", "subscriptionReceived"]],
  ["payment_org_member_recharge", ["orgRecharge", "paymentReceived"]],
  ["payment_personal_recharge", ["personalRecharge", "paymentReceived"]],
  ["admin_credit_increase", ["adminIncrease", "adminAdjustment"]],
  ["admin_credit_decrease", ["adminDecrease", "adminAdjustment"]],
  ["org_credit_allocate", ["orgAllocate", "orgTransfer"]],
  ["org_credit_reduce", ["orgReduce", "orgTransfer"]],
  ["org_credit_departure_sweep", ["orgDepartureSweep", "orgTransfer"]],
  ["org_credit_refund_sweep", ["orgRefundSweep", "orgTransfer"]],
  ["admin_recharge", ["adminRecharge", "adminRechargeReceived"]],
]);

function formatNumber(value: number, language: string): string {
  return new Intl.NumberFormat(language, { maximumFractionDigits: 0 }).format(value);
}

function formatDateTime(value: string, language: string): string {
  const date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "—";
  return new Intl.DateTimeFormat(language, {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(date);
}

export function CreditUsageTab({ summary, language, enabled, onRetrySummary }: {
  summary?: CreditSummary;
  language: string;
  enabled: boolean;
  onRetrySummary?: () => void;
}) {
  const { t } = useTranslation();
  const [category, setCategory] = useState<CreditTransactionCategory | "pending">("all");
  const [activityView, setActivityView] = useState<"daily" | "weekly" | "cumulative">("daily");
  const [page, setPage] = useState(1);
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [projectId, setProjectId] = useState("");
  const [featureKey, setFeatureKey] = useState("");
  const [model, setModel] = useState("");
  const chartScroll = useRef<HTMLDivElement>(null);
  const dashboardQuery = useCreditTransactions({ category: "all", page: 1, pageSize: 100 }, enabled);
  const filterOptionsQuery = useCreditFilterOptions(enabled);
  const transactionsQuery = useCreditTransactions({
    category: category === "pending" ? "all" : category,
    status: category === "pending" ? "pending" : undefined,
    page,
    pageSize: 20,
    startAt: dateBoundary(startDate),
    endAt: dateBoundary(endDate, true),
    projectId: projectId || undefined,
    featureKey: featureKey || undefined,
    model: model || undefined,
  }, enabled);
  const dashboardItems = dashboardQuery.data?.data.items ?? [];
  const transactionPage = transactionsQuery.data?.data;
  const visibleTransactions = transactionPage?.items ?? [];
  const visibleTotal = transactionPage?.total ?? 0;
  const totalPages = Math.max(1, Math.ceil(visibleTotal / 20));
  const filterOptions = filterOptionsQuery.data?.data;
  const dashboard = useMemo(() => {
    const spentByDay = new Map<string, number>();
    for (const item of dashboardItems) {
      if (item.category !== "spent" || !item.occurred_at) continue;
      const date = new Date(item.occurred_at);
      if (!Number.isFinite(date.getTime())) continue;
      const key = localDateKey(date);
      spentByDay.set(key, (spentByDay.get(key) ?? 0) + Math.abs(item.delta));
    }

    const activeDays = [...spentByDay.keys()].sort();
    let longestStreak = 0;
    let currentStreak = 0;
    let previousDay: number | null = null;
    for (const key of activeDays) {
      const timestamp = Date.parse(key);
      currentStreak = previousDay !== null && timestamp - previousDay === 86_400_000
        ? currentStreak + 1
        : 1;
      longestStreak = Math.max(longestStreak, currentStreak);
      previousDay = timestamp;
    }

    const sampledSpent = [...spentByDay.values()].reduce((sum, value) => sum + value, 0);
    const sampledWeeks = activeDays.length > 1
      ? Math.max(
          1,
          Math.ceil(
            (Date.parse(activeDays[activeDays.length - 1]) - Date.parse(activeDays[0])) /
              (7 * 86_400_000),
          ),
        )
      : 1;
    const dailyPeak = Math.max(0, ...spentByDay.values());
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 364);
    const heatmap: Array<{ key: string; amount: number } | null> = Array.from(
      { length: start.getDay() },
      () => null,
    );
    for (let offset = 0; offset < 365; offset += 1) {
      const date = new Date(start);
      date.setDate(start.getDate() + offset);
      const key = localDateKey(date);
      heatmap.push({ key, amount: spentByDay.get(key) ?? 0 });
    }
    const monthFormat = new Intl.DateTimeFormat(language, { month: "short" });
    const weeksCount = Math.ceil(heatmap.length / 7);
    const months = heatmap.flatMap((day, index) => {
      if (!day?.key.endsWith("-01")) return [];
      return [{
        key: day.key,
        label: monthFormat.format(new Date(`${day.key}T00:00:00`)),
        position: ((Math.floor(index / 7) + 0.5) / weeksCount) * 100,
      }];
    });
    const weeks = Array.from({ length: weeksCount }, (_, index) => {
      const days = heatmap.slice(index * 7, index * 7 + 7).filter((day) => day !== null);
      return {
        key: days[0]?.key ?? `week-${index}`,
        endKey: days[days.length - 1]?.key ?? `week-${index}`,
        amount: days.reduce((sum, day) => sum + day.amount, 0),
      };
    });
    let cumulativeAmount = 0;
    const cumulativeValues = weeks.map((week) => {
      cumulativeAmount += week.amount;
      return cumulativeAmount;
    });
    const cumulativePeak = Math.max(1, ...cumulativeValues);
    const cumulativePoints = cumulativeValues.map((value, index) => ({
      x: ((index + 0.5) / cumulativeValues.length) * 1000,
      y: 130 - (value / cumulativePeak) * 110,
    }));
    const cumulativeLine = cumulativePoints
      .map((point, index) => `${index === 0 ? "M" : "L"}${point.x},${point.y}`)
      .join(" ");
    const cumulativeArea = `${cumulativeLine} L1000,140 L0,140 Z`;
    return {
      dailyPeak,
      weeklyAverage: sampledSpent / sampledWeeks,
      activeDays: activeDays.length,
      longestStreak,
      heatmap,
      months,
      weeks,
      weeklyPeak: Math.max(0, ...weeks.map((week) => week.amount)),
      cumulativeLine,
      cumulativeArea,
      cumulativePoints,
      cumulativeValues,
    };
  }, [dashboardItems, language]);

  const chartReady = Boolean(dashboardQuery.data) && dashboard.dailyPeak > 0;
  useEffect(() => {
    const chart = chartScroll.current;
    if (enabled && chartReady && chart) chart.scrollLeft = chart.scrollWidth;
  }, [activityView, chartReady, enabled]);

  const resetPage = (update: () => void) => {
    update();
    setPage(1);
  };

  const categories = ["all", "earned", "spent", "refunded", "pending"] as const;
  const views = ["daily", "weekly", "cumulative"] as const;
  const hasFilters = category !== "all" || Boolean(startDate || endDate || projectId || featureKey || model);
  const clearFilters = () => {
    resetPage(() => {
      setCategory("all");
      setStartDate("");
      setEndDate("");
      setProjectId("");
      setFeatureKey("");
      setModel("");
    });
  };
  const columns = ["time", "feature", "project", "status", "change", "balance"]
    .map((key) => ({ label: t(`credits.columns.${key}`), numeric: key === "change" || key === "balance" }));
  const stats = [
    ["totalSpent", summary?.spent],
    ["dailyPeak", dashboardQuery.data ? dashboard.dailyPeak : undefined],
    ["weeklyAverage", dashboardQuery.data ? dashboard.weeklyAverage : undefined],
    ["activeDays", dashboardQuery.data ? dashboard.activeDays : undefined],
    ["longestStreak", dashboardQuery.data ? dashboard.longestStreak : undefined],
  ] as const;

  return (
    <div className="@container space-y-4">
      {onRetrySummary && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-warning/10 px-3 py-2 text-sm">
          <p role="alert">{t("credits.summaryLoadFailed")}</p>
          <Button variant="ghost" className={CREDIT_SECONDARY_ACTION_CLASS} onClick={onRetrySummary}>
            {t("credits.retry")}
          </Button>
        </div>
      )}
      <dl className="grid grid-cols-2 gap-2 @[540px]:grid-cols-3 @[900px]:grid-cols-5">
        {stats.map(([key, value]) => (
          <div key={key} className={cn(CREDIT_PANEL_CLASS, interactionStyles.subtleHover, "min-w-0 p-3 sm:p-4",
            key === "totalSpent" && "col-span-2 bg-primary/10 @[900px]:col-span-1")}>
            <dt className="text-xs leading-5 text-muted-foreground">{t(`credits.centerModal.usage.${key}`)}</dt>
            <dd className="mt-1 break-words text-xl font-semibold tabular-nums">
              {typeof value === "number" ? formatNumber(value, language) : "—"}
            </dd>
          </div>
        ))}
      </dl>
      <section className={cn(CREDIT_PANEL_CLASS, "min-w-0 p-3 sm:p-4")}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-semibold">{t("credits.centerModal.usage.activity")}</h3>
            {dashboardQuery.data && (
              <p className="mt-1 text-xs text-muted-foreground">
                {t("credits.centerModal.usage.sampled", { count: dashboardItems.length })}
              </p>
            )}
          </div>
          <div className="inline-flex flex-wrap gap-1 rounded-full bg-foreground/5 p-1" role="group"
            aria-label={t("credits.centerModal.usage.activity")}>
            {views.map((view) => (
              <Button key={view} variant="ghost" size="sm" aria-pressed={activityView === view}
                onClick={() => setActivityView(view)}
                className={cn("rounded-full px-3 text-xs", activityView === view && "bg-primary/15 text-primary")}>
                {t(`credits.centerModal.usage.${view}`)}
              </Button>
            ))}
          </div>
        </div>
        {dashboardQuery.isPending ? (
          <CreditDetailsState text={t("common.loading")} loading />
        ) : dashboardQuery.isError ? (
          <CreditDetailsState text={t("credits.transactionsLoadFailed")} onRetry={() => void dashboardQuery.refetch()} />
        ) : dashboard.dailyPeak === 0 ? (
          <CreditDetailsState text={t("credits.empty")} />
        ) : (
          <div ref={chartScroll} className="ui-scrollbar mt-1 overflow-x-auto pb-2 pt-9" tabIndex={0}
            role="region" aria-label={t("credits.centerModal.usage.activity")}>
            <div className="min-w-[720px]">
              {activityView === "cumulative" ? (
                <div className="relative h-[140px]">
                  <svg viewBox="0 0 1000 140" className="h-[140px] w-full" preserveAspectRatio="none" aria-label={t("credits.centerModal.usage.cumulative")}>
                    {[20, 50, 80, 110, 140].map((y) => (
                      <line key={y} x1="0" x2="1000" y1={y} y2={y} stroke="currentColor" className="text-foreground/10" strokeWidth="1" />
                    ))}
                    <path d={dashboard.cumulativeArea} fill="currentColor" className="text-primary/18" />
                    <path d={dashboard.cumulativeLine} fill="none" stroke="currentColor" className="text-primary" strokeWidth="2" vectorEffect="non-scaling-stroke" />
                  </svg>
                  <div className="absolute inset-0 grid" style={{ gridTemplateColumns: `repeat(${dashboard.weeks.length}, minmax(0, 1fr))` }}>
                    {dashboard.weeks.map((week, index) => {
                      const point = dashboard.cumulativePoints[index];
                      return (
                        <div key={week.key} className="group relative h-full">
                          <span className="pointer-events-none absolute inset-y-0 left-1/2 hidden w-px bg-primary/45 group-hover:block" />
                          <span
                            className="pointer-events-none absolute left-1/2 hidden size-2.5 -translate-x-1/2 rounded-full border-2 border-card bg-primary group-hover:block"
                            style={{ top: `${(point?.y ?? 130) - 5}px` }}
                          />
                          <ActivityTooltip
                            label={formatActivityRange(week.key, week.endKey, language)}
                            value={formatNumber(dashboard.cumulativeValues[index] ?? 0, language)}
                            className="left-1/2 -translate-x-1/2"
                            style={{ top: `${Math.max(0, (point?.y ?? 130) - 42)}px` }}
                          />
                        </div>
                      );
                    })}
                  </div>
                </div>
              ) : activityView === "weekly" ? (
                <div className="grid h-24 auto-cols-fr grid-flow-col items-end gap-1">
                  {dashboard.weeks.map((week) => {
                    const intensity = dashboard.weeklyPeak > 0
                      ? Math.ceil((week.amount / dashboard.weeklyPeak) * 4)
                      : 0;
                    return (
                      <span
                        key={week.key}
                        className={cn(
                          "group relative w-full rounded-[2px] transition-colors duration-[var(--duration-fast)] hover:z-10 hover:bg-primary hover:ring-2 hover:ring-primary/25 motion-reduce:transition-none",
                          intensity === 0 && "bg-foreground/5",
                          intensity === 1 && "bg-primary/20",
                          intensity === 2 && "bg-primary/40",
                          intensity === 3 && "bg-primary/65",
                          intensity === 4 && "bg-primary",
                        )}
                        style={{ height: `${Math.max(5, (week.amount / Math.max(1, dashboard.weeklyPeak)) * 100)}%` }}
                      >
                        <ActivityTooltip
                          label={formatActivityRange(week.key, week.endKey, language)}
                          value={formatNumber(week.amount, language)}
                        />
                      </span>
                    );
                  })}
                </div>
              ) : (
                <div className="grid auto-cols-fr grid-flow-col grid-rows-7 gap-1">
                  {dashboard.heatmap.map((day, index) => {
                    const intensity = day && dashboard.dailyPeak > 0
                      ? Math.ceil((day.amount / dashboard.dailyPeak) * 4)
                      : 0;
                    return day ? (
                      <span
                        key={day.key}
                        className={cn(
                          "group relative h-2.5 rounded-[2px] transition-colors duration-[var(--duration-fast)] hover:z-10 hover:bg-primary hover:ring-2 hover:ring-primary/25 motion-reduce:transition-none",
                          intensity === 0 && "bg-foreground/5",
                          intensity === 1 && "bg-primary/20",
                          intensity === 2 && "bg-primary/40",
                          intensity === 3 && "bg-primary/65",
                          intensity === 4 && "bg-primary",
                        )}
                      >
                        <ActivityTooltip
                          label={formatActivityDate(day.key, language)}
                          value={formatNumber(day.amount, language)}
                        />
                      </span>
                    ) : <span key={`empty-${index}`} className="h-2.5" />;
                  })}
                </div>
              )}
              <div className="relative mt-2 h-5 text-xs text-muted-foreground">
                {dashboard.months.map((month) => (
                  <span key={month.key} className="absolute -translate-x-1/2 whitespace-nowrap"
                    style={{ left: `${Math.min(98, Math.max(2, month.position))}%` }}>
                    {month.label}
                  </span>
                ))}
              </div>
            </div>
          </div>
        )}
      </section>

      <section className={cn(CREDIT_PANEL_CLASS, "overflow-hidden")} aria-label={t("credits.transactionHistory")}>
        <div className="space-y-3 p-3 sm:p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold">{t("credits.transactionHistory")}</h3>
            <div className="flex flex-wrap gap-1" role="group" aria-label={t("credits.transactionHistory")}>
              {categories.map((value) => (
                <Button key={value} variant="ghost" size="sm" aria-pressed={category === value}
                  onClick={() => resetPage(() => setCategory(value))}
                  className={cn("rounded-full px-3 text-xs text-muted-foreground",
                    category === value && "bg-primary/15 text-primary")}>
                  {t(`credits.category.${value}`)}
                </Button>
              ))}
            </div>
          </div>
          <div className="grid grid-cols-2 gap-2 @[620px]:grid-cols-5">
            <label className="min-w-0 space-y-1 text-xs text-muted-foreground">
              <span>{t("credits.startDate")}</span>
              <Input type="date" value={startDate} max={endDate || undefined}
                onChange={(event) => resetPage(() => setStartDate(event.target.value))}
                className="h-9 w-full min-w-0 rounded-[8px] text-xs" />
            </label>
            <label className="min-w-0 space-y-1 text-xs text-muted-foreground">
              <span>{t("credits.endDate")}</span>
              <Input type="date" value={endDate} min={startDate || undefined}
                onChange={(event) => resetPage(() => setEndDate(event.target.value))}
                className="h-9 w-full min-w-0 rounded-[8px] text-xs" />
            </label>
            <UsageFilterSelect value={projectId} onChange={(value) => resetPage(() => setProjectId(value))}
              label={t("credits.projectFilter")} all={t("credits.allProjects")} options={filterOptions?.projects ?? []} />
            <UsageFilterSelect value={featureKey} onChange={(value) => resetPage(() => setFeatureKey(value))}
              label={t("credits.featureFilter")} all={t("credits.allFeatures")} options={filterOptions?.features ?? []} />
            <UsageFilterSelect value={model} onChange={(value) => resetPage(() => setModel(value))}
              label={t("credits.modelFilter")} all={t("credits.allModels")} options={filterOptions?.models ?? []} />
          </div>
          {hasFilters && (
            <Button variant="ghost" size="sm" className={CREDIT_SECONDARY_ACTION_CLASS} onClick={clearFilters}>
              {t("credits.clearFilters")}
            </Button>
          )}
        </div>

        {transactionsQuery.isPending ? (
          <CreditDetailsState text={t("common.loading")} loading />
        ) : transactionsQuery.isError ? (
          <CreditDetailsState text={t("credits.transactionsLoadFailed")} onRetry={() => void transactionsQuery.refetch()} />
        ) : visibleTransactions.length === 0 ? (
          <CreditDetailsState text={t("credits.centerModal.usage.noRecords")} />
        ) : (
          <CreditRecordTable columns={columns} label={t("credits.transactionHistory")}>
            {visibleTransactions.map((item) => {
              const source = TRANSACTION_SOURCE_COPY.get(item.reason ?? "");
              const tone = item.status === "pending" ? "warning" : item.status === "refunded" ? "neutral" : "success";
              return (
                <tr role="row" key={item.id} className={CREDIT_RECORD_ROW_CLASS}>
                  <CreditRecordCell label={columns[0].label} className="text-xs tabular-nums text-muted-foreground">
                    {item.occurred_at ? formatDateTime(item.occurred_at, language) : "—"}
                  </CreditRecordCell>
                  <CreditRecordCell label={columns[1].label}>
                    <div className="font-medium">{source ? t(`credits.transactionSource.${source[0]}`) : item.feature_label || "—"}</div>
                    <div className="mt-1 text-xs text-muted-foreground">{source ? t(`credits.transactionSource.${source[1]}`) : item.model || "—"}</div>
                  </CreditRecordCell>
                  <CreditRecordCell label={columns[2].label}>{item.project_name || "—"}</CreditRecordCell>
                  <CreditRecordCell label={columns[3].label}>
                    <CreditRecordStatus tone={tone}>{t(`credits.status.${item.status}`)}</CreditRecordStatus>
                  </CreditRecordCell>
                  <CreditRecordCell label={columns[4].label} numeric className={cn("font-semibold", item.delta > 0 && "text-success")}>
                    {item.delta > 0 ? "+" : ""}{formatNumber(item.delta, language)}
                  </CreditRecordCell>
                  <CreditRecordCell label={columns[5].label} numeric className="text-muted-foreground">
                    {item.balance_after == null ? "—" : formatNumber(item.balance_after, language)}
                  </CreditRecordCell>
                </tr>
              );
            })}
          </CreditRecordTable>
        )}
        {transactionPage && (
          <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-border/70 p-3 text-xs text-muted-foreground">
            <span aria-live="polite">{t("credits.centerModal.usage.recordCount", { count: visibleTotal })}</span>
            {totalPages > 1 || page > 1 ? (
              <div className="flex items-center gap-2">
                <Button variant="ghost" size="icon" className="rounded-[8px]" disabled={page <= 1}
                  onClick={() => setPage((current) => current - 1)} aria-label={t("credits.centerModal.usage.previousPage")}>
                  <ChevronLeft aria-hidden="true" />
                </Button>
                <span>{t("credits.centerModal.usage.page", { page, total: totalPages })}</span>
                <Button variant="ghost" size="icon" className="rounded-[8px]" disabled={page >= totalPages}
                  onClick={() => setPage((current) => current + 1)} aria-label={t("credits.centerModal.usage.nextPage")}>
                  <ChevronRight aria-hidden="true" />
                </Button>
              </div>
            ) : null}
          </footer>
        )}
      </section>
    </div>
  );
}

function UsageFilterSelect({ value, onChange, label, all, options }: {
  value: string;
  onChange: (value: string) => void;
  label: string;
  all: string;
  options: Array<{ value: string; label: string }>;
}) {
  const id = useId();
  return (
    <div className="min-w-0 space-y-1 text-xs text-muted-foreground">
      <label className="block" htmlFor={id}>{label}</label>
      <select id={id} value={value} onChange={(event) => onChange(event.target.value)}
        className="block h-9 w-full min-w-0 truncate rounded-[8px] border border-input bg-background px-2 text-xs text-foreground focus-visible:outline-2 focus-visible:outline-primary">
        <option value="">{all}</option>
        {options.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
      </select>
    </div>
  );
}

function ActivityTooltip({ label, value, className, style }: { label: string; value: string; className?: string; style?: { top: string } }) {
  const { t } = useTranslation();
  return (
    <span
      role="tooltip"
      style={style}
      className={cn(
        "pointer-events-none absolute z-20 hidden whitespace-nowrap rounded-md border border-white/12 bg-card px-2.5 py-1.5 text-xs font-medium text-foreground shadow-xl group-hover:block",
        !style && "bottom-[calc(100%+8px)] left-1/2 -translate-x-1/2",
        className,
      )}
    >
      {label} · {value} {t("credits.short")}
    </span>
  );
}

function dateBoundary(value: string, end = false): string | undefined {
  if (!value) return undefined;
  const date = new Date(`${value}T00:00:00`);
  if (!Number.isFinite(date.getTime())) return undefined;
  if (end) date.setDate(date.getDate() + 1);
  return date.toISOString();
}

function localDateKey(date: Date): string {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function formatActivityDate(value: string, language: string): string {
  return new Intl.DateTimeFormat(language, { month: "numeric", day: "numeric" }).format(
    new Date(`${value}T00:00:00`),
  );
}

function formatActivityRange(start: string, end: string, language: string): string {
  return `${formatActivityDate(start, language)} - ${formatActivityDate(end, language)}`;
}
