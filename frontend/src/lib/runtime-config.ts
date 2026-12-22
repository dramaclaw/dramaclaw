// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { z } from "zod";
import type { BrowserModelSourceConfig } from "@/features/canvas/application/browserModelSource";

export const RuntimeConfigResponse = z.object({
  ok: z.literal(true),
  data: z.object({
    edition: z.enum(["ce", "ee"]),
    auth_required: z.boolean(),
    library_oss: z.boolean().optional(),
    instance_id: z.string().optional(),
    agent_canvas_executor: z.enum(["browser", "server"]).optional(),
    openfilm_studio_enabled: z.boolean().optional(),
    browser_model_asset_base: z.string().nullable().optional(),
    browser_model_hf_endpoint: z.string().nullable().optional(),
    browser_ort_wasm_base: z.string().nullable().optional(),
  }),
});

const AuthUiConfigResponse = z.object({
  ok: z.literal(true),
  data: z.object({
    phone_otp_entry_visible: z.boolean(),
  }),
});

export interface RuntimeConfig {
  edition: "ce" | "ee";
  authRequired: boolean;
  libraryOss?: boolean;
  phoneOtpEntryVisible: boolean;
  instanceId?: string;
  agentCanvasExecutor: "browser" | "server";
  openFilmStudioEnabled: boolean;
  /** 浏览器端推理模型与 wasm 的来源；全为 null 表示走 transformers.js 默认源。 */
  browserModelSource: BrowserModelSourceConfig;
}

const DEFAULT_BROWSER_MODEL_SOURCE: BrowserModelSourceConfig = {
  assetBase: null,
  hfEndpoint: null,
  ortWasmBase: null,
};

let runtimeConfig: RuntimeConfig = {
  edition: "ee",
  authRequired: true,
  agentCanvasExecutor: "browser",
  openFilmStudioEnabled: false,
  phoneOtpEntryVisible: false,
  browserModelSource: DEFAULT_BROWSER_MODEL_SOURCE,
};

function fallbackRuntimeConfig(): RuntimeConfig {
  return import.meta.env.VITE_EDITION === "ce"
    ? {
        edition: "ce",
        authRequired: false,
        phoneOtpEntryVisible: false,
        agentCanvasExecutor: "browser",
        openFilmStudioEnabled: false,
        browserModelSource: DEFAULT_BROWSER_MODEL_SOURCE,
      }
    : {
        edition: "ee",
        authRequired: true,
        phoneOtpEntryVisible: false,
        agentCanvasExecutor: "browser",
        openFilmStudioEnabled: false,
        browserModelSource: DEFAULT_BROWSER_MODEL_SOURCE,
      };
}

async function loadPhoneOtpEntryVisibility(): Promise<boolean> {
  try {
    const response = await fetch("/api/v1/auth/ui-config", {
      credentials: "include",
      cache: "no-store",
    });
    if (!response.ok) throw new Error(`GET /api/v1/auth/ui-config -> ${response.status}`);
    const body = await response.json();
    return AuthUiConfigResponse.parse(body).data.phone_otp_entry_visible;
  } catch (error) {
    // Older or temporarily unavailable EE backends must keep the entry dark.
    // eslint-disable-next-line no-console
    console.warn("[runtime-config] auth UI config load failed:", error);
    return false;
  }
}

export async function loadRuntimeConfig(): Promise<void> {
  try {
    const response = await fetch("/api/v1/config", { credentials: "include", cache: "no-store" });
    if (!response.ok) throw new Error(`GET /api/v1/config -> ${response.status}`);
    const body = await response.json();
    const parsed = RuntimeConfigResponse.parse(body);
    const phoneOtpEntryVisible =
      parsed.data.edition === "ee" ? await loadPhoneOtpEntryVisibility() : false;
    runtimeConfig = {
      edition: parsed.data.edition,
      authRequired: parsed.data.auth_required,
      libraryOss: parsed.data.library_oss,
      phoneOtpEntryVisible,
      instanceId: parsed.data.instance_id,
      agentCanvasExecutor: parsed.data.agent_canvas_executor ?? "browser",
      openFilmStudioEnabled: parsed.data.openfilm_studio_enabled ?? false,
      browserModelSource: {
        assetBase: parsed.data.browser_model_asset_base || null,
        hfEndpoint: parsed.data.browser_model_hf_endpoint || null,
        ortWasmBase: parsed.data.browser_ort_wasm_base || null,
      },
    };
  } catch (error) {
    // eslint-disable-next-line no-console
    console.warn("[runtime-config] load failed:", error);
    runtimeConfig = fallbackRuntimeConfig();
  }
}

export function isCeRuntime(): boolean {
  return runtimeConfig.edition === "ce";
}

export function authRequired(): boolean {
  return runtimeConfig.authRequired;
}

export function agentCanvasExecutorIsServer(): boolean {
  return runtimeConfig.agentCanvasExecutor === "server";
}

export function openFilmStudioEnabled(): boolean {
  return runtimeConfig.openFilmStudioEnabled;
}

export function phoneOtpEntryVisible(): boolean {
  return runtimeConfig.phoneOtpEntryVisible;
}

export function browserModelSource(): BrowserModelSourceConfig {
  return runtimeConfig.browserModelSource;
}

export function libraryOssEnabled(): boolean {
  return runtimeConfig.edition === "ee" && runtimeConfig.libraryOss === true;
}
