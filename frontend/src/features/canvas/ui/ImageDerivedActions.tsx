// SPDX-License-Identifier: Elastic-2.0
import { useState } from "react";
import { useTranslation } from 'react-i18next';
import { useFreezoneImageModels } from "../hooks/useFreezoneImageModels";
import { CreditCostInline } from "@/components/credit-cost-inline";
import { useGenerationCreditCost } from "@/lib/queries/generation-credit-cost";
import { BillingRuleNotConfiguredError } from "@/lib/api-errors";
import { UiChipButton } from "@/components/ui";
import { TOOLBAR_TEXT_BUTTON_CLASS } from "./nodeToolbarStyles";
import { NodeToolbar, Position } from "@xyflow/react";
import { ProviderModelPicker } from "./ProviderModelPicker";
import { ZoomScaledToolbar } from "./ZoomScaledToolbar";
import { NODE_TOOLBAR_CLASS } from "./nodeToolbarConfig";
import { CANVAS_NODE_TOOLBAR_PILL_CLASS } from "./nodeFrameStyles";
import {
  NODE_GENERATE_BUTTON_BASE_CLASS,
  NODE_GENERATE_BUTTON_DISABLED_CLASS,
  NODE_GENERATE_BUTTON_ENABLED_CLASS,
} from "./nodeControlStyles";
import { ArrowUp, X, Film, Shapes } from "lucide-react";
import {
  type CanvasNode,
  resolveNodeSourceImageUrl,
} from "../domain/canvasNodes";
import { useCanvasStore } from "@/stores/canvasStore";
import { selectNodeExclusively } from "@/features/canvas/application/nodeSelection";
import { readUrl } from "@/lib/url-params";
import {
  generateDerivedMedia,
  type DerivedMediaKind,
} from "../application/derivedMedia";

const G26_MODELS = ["LingShan-G26-Fast", "LingShan-G26-Pro"];

export function useDerivedImageCost(kind: DerivedMediaKind, previousModelId?: string) {
  const { t } = useTranslation();
  const catalog = useFreezoneImageModels();
  const [selectedId, setSelectedId] = useState(previousModelId);
  const models = catalog.models.filter((m) =>
    m.providerId === "newapi" && G26_MODELS.includes(m.apiModel) &&
    m.derivedOutputFormats?.includes(kind),
  );
  // Only default a new action. A stale selection needs an explicit replacement.
  const model = selectedId
    ? models.find((m) => m.id === selectedId)
    : models.find((m) => m.apiModel === G26_MODELS[0]) ?? models[0];
  const cost = useGenerationCreditCost(
    "feature",
    model ? "freezone.image_generate" : null,
    {
      surface: "canvas",
      quantity: 1,
      params: {
        catalog_id: model?.catalogId,
        image_selection: model?.apiModel,
        pricing_model: model?.apiModel,
        pricing_quantity: 1,
        size: "1K",
        quality: "low",
      },
    },
  );
  return {
    cost,
    model,
    available: Boolean(model),
    loading: catalog.isLoading || cost.isLoading,
    picker: {
      models,
      selectedModelId: model?.id ?? "",
      onChange: setSelectedId,
      placeholder: t("modelPicker.model"),
    },
  };
}

export function ImageDerivedActions({
  node,
  onOpen,
}: {
  node: CanvasNode;
  onOpen: (id: string, kind: DerivedMediaKind) => void;
}) {
  const { t } = useTranslation();
  if (!resolveNodeSourceImageUrl(node)) return null;
  return (
    <>
      {(["svg", "gif"] as const).map((kind) => (
        <UiChipButton
          key={kind}
          className={TOOLBAR_TEXT_BUTTON_CLASS}
          onClick={(event) => {
            event.stopPropagation();
            onOpen(node.id, kind);
          }}
        >
          {kind === "svg" ? <Shapes size={14} /> : <Film size={14} />}
          {kind === "svg" ? t('canvas.derivedMedia.vector') : t('canvas.derivedMedia.animated')}
        </UiChipButton>
      ))}
    </>
  );
}
export function ImageDerivedOverlay({
  node,
  kind,
  onClose,
}: {
  node: CanvasNode;
  kind: DerivedMediaKind;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { cost, available, loading, model, picker } = useDerivedImageCost(kind);
  const store = useCanvasStore();
  if (
    !["uploadNode", "imageNode", "imageGenNode", "exportImageNode"].includes(
      node.type || "",
    )
  )
    return null;
  const imageUrl = resolveNodeSourceImageUrl(node);
  if (!imageUrl) return null;
  const disabled = !available || loading || Boolean(cost.error);
  const submit = () => {
    const { project, canvas } = readUrl();
    if (!project || disabled || !model) return;
    const id = store.addNode(
      kind === "svg" ? "vectorSvgNode" : "animatedGifNode",
      store.findNodePosition(node.id, 360, 300),
      {
        sourceImageUrl: imageUrl,
        aspectRatio: node.data.aspectRatio || "16:9",
      },
    );
    store.addEdge(node.id, id);
    selectNodeExclusively(id);
    onClose();
    void generateDerivedMedia(
      project,
      id,
      kind,
      imageUrl,
      undefined,
      canvas,
      (patch) => store.updateNodeData(id, patch),
      model,
    );
  };
  const message = loading
    ? t('canvas.derivedMedia.quoteLoading')
    : !available
      ? t('canvas.derivedMedia.imageUnavailable', { format: kind.toUpperCase() })
      : cost.error
        ? cost.error instanceof BillingRuleNotConfiguredError
          ? t('canvas.derivedMedia.billingMissing')
          : t('canvas.derivedMedia.quoteUnavailable')
        : t('canvas.derivedMedia.imageSettings', { format: kind.toUpperCase(), model: model?.label });
  return (
    <NodeToolbar
      nodeId={node.id}
      isVisible
      position={Position.Bottom}
      align="center"
      offset={12}
      className={NODE_TOOLBAR_CLASS}
    >
      <ZoomScaledToolbar origin="top center">
        <div
          className={`flex min-w-[420px] items-center gap-2 not-dark:!bg-surface ${CANVAS_NODE_TOOLBAR_PILL_CLASS}`}
          onClick={(event) => event.stopPropagation()}
        >
          <button
            type="button"
            aria-label={t('canvas.derivedMedia.close')}
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-bg-dark/70 text-text-muted transition-colors hover:bg-bg-dark hover:text-text-dark"
            onClick={onClose}
          >
            <X className="h-4 w-4" />
          </button>
          <div
            title={message}
            className="flex min-w-0 flex-1 items-center gap-1.5 px-2 text-xs text-text-dark"
          >
            {kind === "svg" ? (
              <Shapes className="h-3.5 w-3.5 shrink-0 text-text-muted" />
            ) : (
              <Film className="h-3.5 w-3.5 shrink-0 text-text-muted" />
            )}
            <span className="truncate font-medium">
              {kind === "svg" ? t('canvas.derivedMedia.vector') : t('canvas.derivedMedia.animated')}
            </span>
            {disabled && (
              <span
                role={cost.error ? "alert" : "status"}
                className="text-text-muted"
              >
                {message}
              </span>
            )}
          </div>
          {picker.models.length > 0 && <ProviderModelPicker {...picker} />}
          <CreditCostInline
            display={cost.data?.data.display}
            promotion={cost.data?.data.promotion}
          />
          <button
            type="button"
            aria-label={t('canvas.derivedMedia.generate')}
            title={disabled ? message : t('canvas.derivedMedia.generate')}
            disabled={disabled}
            className={`${NODE_GENERATE_BUTTON_BASE_CLASS} shrink-0 ${disabled ? NODE_GENERATE_BUTTON_DISABLED_CLASS : NODE_GENERATE_BUTTON_ENABLED_CLASS}`}
            onClick={submit}
          >
            <ArrowUp className="h-4 w-4 not-dark:text-text-dark" />
          </button>
        </div>
      </ZoomScaledToolbar>
    </NodeToolbar>
  );
}
