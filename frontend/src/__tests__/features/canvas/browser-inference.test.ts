// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { describe, expect, it, vi } from "vitest";
import {
  CPU_BACKEND,
  GPU_BACKEND,
  loadWithCpuFallback,
  pickInferenceBackend,
} from "@/features/canvas/application/browserInference";

function gpuNavigator(features: string[]) {
  return { gpu: { requestAdapter: async () => ({ features: new Set(features) }) } };
}

describe("pickInferenceBackend", () => {
  it("uses WebGPU fp16 when the adapter supports shader-f16", async () => {
    expect(await pickInferenceBackend(gpuNavigator(["shader-f16"]))).toEqual(GPU_BACKEND);
  });

  it("falls back to WASM q8 when WebGPU lacks shader-f16 (e.g. GT 1030)", async () => {
    expect(await pickInferenceBackend(gpuNavigator([]))).toEqual(CPU_BACKEND);
  });

  it("falls back to WASM q8 without WebGPU, a null adapter, or a throwing adapter", async () => {
    expect(await pickInferenceBackend({})).toEqual(CPU_BACKEND);
    expect(await pickInferenceBackend({ gpu: { requestAdapter: async () => null } })).toEqual(
      CPU_BACKEND,
    );
    const throwing = {
      gpu: {
        requestAdapter: async () => {
          throw new Error("boom");
        },
      },
    };
    expect(await pickInferenceBackend(throwing)).toEqual(CPU_BACKEND);
  });
});

describe("loadWithCpuFallback", () => {
  it("loads only on CPU when fp16 is unsupported", async () => {
    const load = vi.fn(async () => "cpu");
    expect(await loadWithCpuFallback(gpuNavigator([]), load)).toBe("cpu");
    expect(load.mock.calls).toEqual([[CPU_BACKEND]]);
  });

  it("retries on CPU once when GPU init fails", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const load = vi.fn(async (backend: { device: string }) => {
      if (backend.device === "webgpu") {
        throw new Error("The device (webgpu) does not support fp16.");
      }
      return "cpu";
    });
    expect(await loadWithCpuFallback(gpuNavigator(["shader-f16"]), load)).toBe("cpu");
    expect(load.mock.calls).toEqual([[GPU_BACKEND], [CPU_BACKEND]]);
  });

  it("surfaces the CPU error when CPU init also fails", async () => {
    vi.spyOn(console, "warn").mockImplementation(() => {});
    const load = vi.fn(async () => {
      throw new Error("network");
    });
    await expect(loadWithCpuFallback(gpuNavigator(["shader-f16"]), load)).rejects.toThrow(
      "network",
    );
    expect(load).toHaveBeenCalledTimes(2);
  });
});
