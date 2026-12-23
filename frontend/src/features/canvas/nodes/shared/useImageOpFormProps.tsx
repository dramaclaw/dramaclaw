// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { useCallback } from 'react';

import {
  ASSET_BOARD_IMAGE_OP_MAP,
  clearAssetBoardImageOp,
  isAssetBoardImageOpKey,
  runAssetBoardScene360,
} from '@/features/canvas/application/assetBoardImageOps';
import { AssetBoardImageOpChip } from '@/features/canvas/ui/asset-board/AssetBoardImageOpChip';
import { useCanvasStore } from '@/stores/canvasStore';
import type { ImageGenerationFormBoundProps } from './useImageGenerationForm';

type ImageOpFormProps = Partial<Pick<ImageGenerationFormBoundProps,
  'promptLeadingChip' | 'onPromptLeadingChipDelete' | 'promptPlaceholder' |
  'onSubmit' | 'submitDisabled' | 'totalCreditCostDisplay' | 'creditPromotion'
>>;

/** 宫格只提供功能标签和占位文案，提交、校验、报价都由普通图片表单处理。 */
export function useImageOpFormProps(
  nodeId: string,
  { isGenerating }: { isGenerating: boolean },
): ImageOpFormProps | null {
  const opKey = useCanvasStore((state) => {
    const node = state.nodes.find((candidate) => candidate.id === nodeId);
    return (node?.data as { imageOpKey?: unknown } | undefined)?.imageOpKey;
  });
  const handlePanorama = useCallback(() => {
    void runAssetBoardScene360(nodeId);
  }, [nodeId]);
  const handleChipDelete = useCallback(() => clearAssetBoardImageOp(nodeId), [nodeId]);

  if (!isAssetBoardImageOpKey(opKey)) return null;
  const chip = {
    promptLeadingChip: <AssetBoardImageOpChip nodeId={nodeId} opKey={opKey} disabled={isGenerating} />,
    onPromptLeadingChipDelete: handleChipDelete,
    promptPlaceholder: ASSET_BOARD_IMAGE_OP_MAP[opKey].description,
  };
  if (opKey !== 'scene360') return chip;
  return {
    ...chip,
    onSubmit: handlePanorama,
    submitDisabled: isGenerating,
    totalCreditCostDisplay: null,
    creditPromotion: null,
  };
}
