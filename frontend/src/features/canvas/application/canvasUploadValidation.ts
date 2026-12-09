// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import i18n from 'i18next';
import { toast } from 'sonner';

import { isSupportedMediaFile } from './videoFileTypes';

export function isUnsupportedCanvasImage(file: File): boolean {
  return /^image\/hei[cf](?:-sequence)?$/i.test(file.type) || /\.hei[cf]$/i.test(file.name);
}

export function rejectUnsupportedCanvasImage(file: File): boolean {
  if (!isUnsupportedCanvasImage(file)) return false;

  console.warn('[canvas-upload] Unsupported image format', {
    name: file.name,
    type: file.type,
    size: file.size,
  });
  toast.error(i18n.t('node.upload.unsupportedHeif'), { id: 'canvas-unsupported-image-format' });
  return true;
}

export function acceptCanvasMediaFile(file: File): boolean {
  return !rejectUnsupportedCanvasImage(file) && isSupportedMediaFile(file);
}
