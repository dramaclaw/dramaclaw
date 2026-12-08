// SPDX-License-Identifier: Elastic-2.0
import { pikoAssetUrl } from "@/lib/piko-assets";

// Nearest-neighbor 32 px exports preserve pixel edges; hotspots match each tip.
export const PIKO_DEFAULT_CURSOR = `url("${pikoAssetUrl("world/ui/cursors/cursor-default-crisp.png")}") 4 1, default`;
export const PIKO_CHARACTER_CURSOR = `url("${pikoAssetUrl("world/ui/cursors/cursor-character-hover-crisp.png")}") 5 1, pointer`;
