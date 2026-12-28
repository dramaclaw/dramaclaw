// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import type { SettingsPage } from "./settings-dialog";

export const OPEN_SETTINGS_DIALOG_EVENT = "dramaclaw-open-settings-dialog";

export type SettingsDestination = SettingsPage | "freezone-skills" | "freezone-recipes";

export interface OpenSettingsDialogDetail {
  page?: SettingsDestination;
}

export function openSettingsDialog(page?: SettingsDestination): void {
  window.dispatchEvent(
    new CustomEvent<OpenSettingsDialogDetail>(OPEN_SETTINGS_DIALOG_EVENT, {
      detail: { page },
    }),
  );
}
