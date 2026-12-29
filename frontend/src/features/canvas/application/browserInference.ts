// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
//
// 浏览器本地推理（抠图、深度捕捉）选设备：WebGPU 且支持 shader-f16 才走 GPU + fp16，
// 否则走 WASM + q8。两种权重都在 scripts/fetch_browser_models.py 的预拉清单里。
//
// 只看 requestAdapter() 有没有返回不够：GT 1030 这类老卡能开 WebGPU 但没有 shader-f16，
// transformers.js 建 session 时会抛 "The device (webgpu) does not support fp16."。
// GPU 初始化因为别的兼容问题失败时，也再用 CPU 试一次。

export type InferenceBackend = { device: "webgpu"; dtype: "fp16" } | { device: "wasm"; dtype: "q8" };

export const GPU_BACKEND: InferenceBackend = { device: "webgpu", dtype: "fp16" };
export const CPU_BACKEND: InferenceBackend = { device: "wasm", dtype: "q8" };

type GpuAdapterLike = { features: { has(name: string): boolean } };
type NavigatorWithGpu = { gpu?: { requestAdapter(): Promise<GpuAdapterLike | null> } };

export async function pickInferenceBackend(navigator: unknown): Promise<InferenceBackend> {
  const gpu = (navigator as NavigatorWithGpu).gpu;
  if (!gpu) {
    return CPU_BACKEND;
  }
  try {
    const adapter = await gpu.requestAdapter();
    return adapter?.features.has("shader-f16") ? GPU_BACKEND : CPU_BACKEND;
  } catch {
    return CPU_BACKEND;
  }
}

/** 按选中的设备建 pipeline；GPU 初始化失败就回退 CPU 重建一次，CPU 再失败照常抛出。 */
export async function loadWithCpuFallback<T>(
  navigator: unknown,
  load: (backend: InferenceBackend) => Promise<T>,
): Promise<T> {
  const backend = await pickInferenceBackend(navigator);
  if (backend.device === "wasm") {
    return load(CPU_BACKEND);
  }
  try {
    return await load(GPU_BACKEND);
  } catch (err) {
    console.warn("WebGPU inference init failed, falling back to WASM", err);
    return load(CPU_BACKEND);
  }
}
