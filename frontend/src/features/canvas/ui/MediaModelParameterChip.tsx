import { SlidersHorizontal } from "lucide-react";
import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

import type { MediaModelParameterDefinition } from '@/features/canvas/domain/modelCatalogPayload';
import { GEN_MODE_TO_CATALOG_MODE } from "@/features/canvas/nodes/shared/videoModelCapabilities";
import { NODE_TEXT_CONTROL_TRIGGER_CLASS } from "@/features/canvas/ui/nodeControlStyles";

interface Props {
  parameters?: MediaModelParameterDefinition[];
  values?: Record<string, unknown>;
  mode?: string;
  onChange: (values: Record<string, unknown>) => void;
}

const SERVER_MANAGED_PARAMETER_KEYS = new Set(["thinking_level"]);

export function userSelectableMediaModelParameters(
  parameters: MediaModelParameterDefinition[] | undefined,
  mode?: string,
): MediaModelParameterDefinition[] {
  const normalizedMode = mode ? MODE_ALIASES[mode] ?? mode : "";
  return (parameters ?? []).filter((item) => {
    if (SERVER_MANAGED_PARAMETER_KEYS.has(item.key)) return false;
    if (!item.modes?.length) return true;
    return Boolean(mode && (item.modes.includes(mode) || item.modes.includes(normalizedMode)));
  });
}

export function MediaModelParameterChip({ parameters, values = {}, mode, onChange }: Props) {
  const { t } = useTranslation();
  const visible = useMemo(
    () => userSelectableMediaModelParameters(parameters, mode),
    [mode, parameters],
  );

  if (!visible.length) return null;
  const setValue = (key: string, value: unknown) => onChange({ ...values, [key]: value });

  return (
    <Popover>
      <PopoverTrigger
        type="button"
        title={t("canvas.modelParams.title")}
        className={NODE_TEXT_CONTROL_TRIGGER_CLASS}
        onClick={(event) => event.stopPropagation()}
      >
        <SlidersHorizontal className="h-3.5 w-3.5" />
        <span>{t("canvas.modelParams.title")}</span>
      </PopoverTrigger>
      <PopoverContent
        aria-label={t("canvas.modelParams.title")}
        side="top"
        sideOffset={8}
        positionerClassName="z-[10000]"
        className="canvas-node-transient-ui nodrag nopan nowheel ui-scrollbar max-h-(--available-height) max-w-(--available-width) space-y-3 overflow-y-auto overscroll-contain bg-popover p-3 text-popover-foreground"
        onClick={(event) => event.stopPropagation()}
        onPointerDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => { if (event.key !== "Escape") event.stopPropagation(); }}
      >
        {visible.map((item) => {
          const value = values[item.key] ?? item.default ?? (item.control === "switch" ? false : "");
          return (
            <label key={item.key} className="block space-y-1.5">
              <span className="block text-xs">{item.label || item.key}</span>
              {item.control === "switch" ? (
                <input type="checkbox" checked={Boolean(value)} onChange={(e) => setValue(item.key, e.target.checked)} />
              ) : item.control === "select" || item.control === "multiselect" ? (
                <select
                  multiple={item.control === "multiselect"}
                  className="min-h-8 w-full rounded border border-border-dark bg-bg-dark px-2 text-xs text-text-dark"
                  value={
                    item.control === "multiselect" && Array.isArray(value)
                      ? value.map(optionToken)
                      : optionToken(value)
                  }
                  onChange={(e) => setValue(item.key, item.control === "multiselect"
                    ? Array.from(e.target.selectedOptions, (option) => optionValue(item, option.value))
                    : optionValue(item, e.target.value))}
                >
                  {!item.required && item.control !== "multiselect" && <option value="">{t("canvas.modelParams.defaultOption")}</option>}
                  {(item.options ?? []).map((option) => {
                    const token = optionToken(option);
                    return <option key={token} value={token}>{String(option)}</option>;
                  })}
                </select>
              ) : (
                <input
                  type={item.control === "number" ? "number" : "text"}
                  className="h-8 w-full rounded border border-border-dark bg-bg-dark px-2 text-xs text-text-dark"
                  value={String(value)}
                  min={item.min}
                  max={item.max}
                  step={item.step}
                  onChange={(e) => setValue(
                    item.key,
                    item.control === "number"
                      ? (e.target.value === "" ? undefined : Number(e.target.value))
                      : e.target.value,
                  )}
                />
              )}
            </label>
          );
        })}
      </PopoverContent>
    </Popover>
  );
}

const MODE_ALIASES: Record<string, string> = {
  ...GEN_MODE_TO_CATALOG_MODE,
};

export function filterMediaModelParamsForMode(
  parameters: MediaModelParameterDefinition[] | undefined,
  values: Record<string, unknown> | undefined,
  mode: string,
): Record<string, unknown> {
  const normalizedMode = MODE_ALIASES[mode] ?? mode;
  const allowed = new Set(
    userSelectableMediaModelParameters(parameters, normalizedMode)
      .map((item) => item.key),
  );
  return Object.fromEntries(
    Object.entries(values ?? {}).filter(([key]) => allowed.has(key)),
  );
}

function optionValue(item: MediaModelParameterDefinition, raw: string): unknown {
  if (!raw) return "";
  return (item.options ?? []).find((option) => optionToken(option) === raw) ?? raw;
}

function optionToken(value: unknown): string {
  if (typeof value === "string") return `string:${value}`;
  if (typeof value === "number") return `number:${String(value)}`;
  if (typeof value === "boolean") return `boolean:${String(value)}`;
  return "";
}
