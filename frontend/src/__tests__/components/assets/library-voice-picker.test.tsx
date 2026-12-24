// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { http, HttpResponse } from "msw";
import ky from "ky";
import { beforeEach, expect, it, vi } from "vitest";
import { server } from "@/__mocks__/msw/server";
import { LibraryVoicePicker } from "@/components/assets/library-voice-picker";
import type { CharacterVoiceSlot } from "@/types/character";

vi.mock("@/lib/api", () => ({
  api: ky.create({ baseUrl: "http://localhost:3000/" }),
}));
const library = vi.fn();
const sync = vi.fn();
vi.mock("@/api/ops", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/api/ops")>()),
  fetchFreezoneVideoCharacterLibrary: () => library(),
  fetchFreezoneAssetLibraryFolders: async () => [],
  syncFreezoneAssetLibraryFromMainline: () => sync(),
}));
const asset = {
  asset_id: "11111111-1111-4111-8111-111111111111",
  name: "女声候选",
  url: "/static/voice.mp3",
  sha256: "a".repeat(64),
  duration_seconds: 4,
  model: null,
};
const empty: CharacterVoiceSlot = {
  slot: "child",
  label: "幼年",
  path: "",
  url: "",
  sha256: "",
  updated_at: "",
  inherited_from_default: false,
  required: false,
};
const occupied: CharacterVoiceSlot = {
  ...empty,
  path: "assets/old.mp3",
  sha256: "b".repeat(64),
  updated_at: "old",
};
const base =
  "http://localhost:3000/api/v1/projects/demo/characters/Lin/voice-samples/child/apply-library";
function show(slot = empty) {
  const client = new QueryClient();
  const onClose = vi.fn();
  const onRefresh = vi.fn().mockResolvedValue(undefined);
  const rendered = render(
    <QueryClientProvider client={client}>
      <LibraryVoicePicker
        project="demo"
        character="Lin"
        slot={slot}
        onClose={onClose}
        onRefresh={onRefresh}
      />
    </QueryClientProvider>,
  );
  return { ...rendered, onClose, onRefresh, client };
}
beforeEach(() => {
  server.resetHandlers();
  vi.clearAllMocks();
  catalog.mockResolvedValue(null);
  library.mockResolvedValue({
    items: [
      {
        id: asset.asset_id,
        name: asset.name,
        media: "audio",
        source: "upload",
        category: "audio",
        audio_url: asset.url,
        voice_design: asset,
      },
    ],
  });
});
it("applies the selected long-lived asset to the exact child slot with CAS and without generating", async () => {
  const inputs: unknown[] = [];
  server.use(
    http.post(base, async ({ request }) => {
      inputs.push(await request.json());
      return HttpResponse.json({
        ok: true,
        data: {
          ...empty,
          path: "assets/child.mp3",
          sha256: asset.sha256,
          updated_at: "new",
        },
      });
    }),
  );
  const { onClose } = show();
  fireEvent.click(await screen.findByRole("button", { name: "使用此声音" }));
  await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
  expect(inputs).toHaveLength(1);
  expect(inputs[0]).toEqual({
    save_request_id: expect.any(String),
    asset_id: asset.asset_id,
    expected_slot: { path: "", sha256: "", updated_at: "" },
    replace_existing: false,
  });
  expect(sync).not.toHaveBeenCalled();
});
it("does not replace an occupied slot until the user confirms", async () => {
  const apply = vi.fn();
  server.use(
    http.post(base, () => {
      apply();
      return HttpResponse.error();
    }),
  );
  const { onClose } = show(occupied);
  fireEvent.click(await screen.findByRole("button", { name: "使用此声音" }));
  expect(await screen.findByText("替换已有声线？")).toBeInTheDocument();
  expect(apply).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "取消" }));
  expect(onClose).toHaveBeenCalledOnce();
  expect(apply).not.toHaveBeenCalled();
});

it("shows the current library name when an asset has been renamed", async () => {
  library.mockResolvedValue({
    items: [
      {
        id: asset.asset_id,
        name: "已改名的女声",
        media: "audio",
        source: "upload",
        category: "audio",
        audio_url: asset.url,
        voice_design: asset,
      },
    ],
  });
  show(occupied);
  fireEvent.click(await screen.findByRole("button", { name: "使用此声音" }));
  expect(await screen.findByText("替换已有声线？")).toBeInTheDocument();
  expect(screen.getByText("已改名的女声")).toBeInTheDocument();
  expect(screen.queryByText(asset.name)).toBeNull();
});
it("retains the exact failed save request for an explicit retry", async () => {
  const inputs: unknown[] = [];
  server.use(
    http.post(base, async ({ request }) => {
      inputs.push(await request.json());
      if (inputs.length === 1)
        return HttpResponse.json(
          {
            ok: false,
            error: "保存失败",
            code: "save_failed",
            retryable: true,
            request_id: "test",
          },
          { status: 503 },
        );
      return HttpResponse.json({
        ok: true,
        data: { ...occupied, sha256: asset.sha256 },
      });
    }),
  );
  const { onClose } = show(occupied);
  fireEvent.click(await screen.findByRole("button", { name: "使用此声音" }));
  fireEvent.click(await screen.findByRole("button", { name: "替换" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("保存失败");
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "重试保存" }));
  await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
  expect(inputs[1]).toEqual(inputs[0]);
  expect(inputs[0]).toEqual(
    expect.objectContaining({
      replace_existing: true,
      expected_slot: {
        path: occupied.path,
        sha256: occupied.sha256,
        updated_at: occupied.updated_at,
      },
    }),
  );
});

it("requires refreshing a changed slot rather than retrying a stale CAS", async () => {
  server.use(
    http.post(base, () =>
      HttpResponse.json(
        {
          ok: false,
          error: "槽位已变化",
          code: "slot_changed",
          retryable: false,
          request_id: "test",
        },
        { status: 409 },
      ),
    ),
  );
  const { onRefresh } = show(occupied);
  fireEvent.click(await screen.findByRole("button", { name: "使用此声音" }));
  fireEvent.click(await screen.findByRole("button", { name: "替换" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("槽位已变化");
  expect(screen.queryByRole("button", { name: "重试保存" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "刷新保存位置" }));
  await waitFor(() => expect(onRefresh).toHaveBeenCalledOnce());
  expect(
    await screen.findByRole("button", { name: "使用此声音" }),
  ).toBeInTheDocument();
});

const catalog = vi.fn();
const importAsset = vi.fn();
vi.mock("@/api/library", async (original) => ({
  ...(await original<typeof import("@/api/library")>()),
  fetchCatalog: () => catalog(),
  forProject: (...args: unknown[]) => importAsset(...args),
}));

const upload = {
  id: "0123456789ab",
  name: "录音",
  media: "audio",
  audio_url: "/clip.WAV?v=2",
};

it("offers ordinary audio and explains unsupported formats", async () => {
  library.mockResolvedValue({
    items: [upload, { ...upload, id: "bad", audio_url: "/bad.flac" }],
  });
  show();
  const buttons = await screen.findAllByRole("button", { name: "使用此声音" });
  expect(buttons).toHaveLength(2);
  expect(buttons.find((b) => !b.hasAttribute("disabled"))).toBeEnabled();
  expect(buttons.find((b) => b.hasAttribute("disabled"))?.title).toMatch(
    /wav/i,
  );
});

const shared = {
  organization: true,
  editable: true,
  items: [
    {
      ...upload,
      id: "org:one",
      scope: "org",
      name: "共享录音",
      audio_url: "/api/v1/projects/demo/library/org/one/files/0",
    },
  ],
};

async function sharedVoiceButton(ext: string) {
  catalog.mockResolvedValue({
    ...shared,
    items: [{ ...shared.items[0], ext }],
  });
  show();
  fireEvent.click(await screen.findByRole("button", { name: "组织共享" }));
  return screen.findByRole("button", { name: "使用此声音" });
}

it("disables unsupported shared audio before import", async () => {
  const button = await sharedVoiceButton("flac");
  expect(button).toBeDisabled();
  expect(button.title).toMatch(/wav/i);
  fireEvent.click(button);
  expect(importAsset).not.toHaveBeenCalled();
});

it("allows shared audio with a dotted uppercase MP3 extension", async () => {
  expect(await sharedVoiceButton(".MP3")).toBeEnabled();
});

it("starts in project and imports shared audio only after confirmation, once across retries", async () => {
  catalog.mockResolvedValue(shared);
  importAsset.mockResolvedValue({ id: "oss:one", raw: { scope: "project" } });
  const inputs: unknown[] = [];
  server.use(
    http.post(base, async ({ request }) => {
      inputs.push(await request.json());
      return HttpResponse.json(
        {
          ok: false,
          code: "save_failed",
          error: "保存失败",
          retryable: true,
          request_id: "test",
        },
        { status: 503 },
      );
    }),
  );
  show(occupied);
  expect(
    await screen.findByRole("button", { name: "当前项目" }),
  ).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(screen.getByRole("button", { name: "组织共享" }));
  expect(screen.getByRole("button", { name: "上传到当前项目" })).toBeEnabled();
  fireEvent.click(await screen.findByRole("button", { name: "使用此声音" }));
  expect(importAsset).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole("button", { name: "替换" }));
  fireEvent.click(await screen.findByRole("button", { name: "重试保存" }));
  await waitFor(() => expect(inputs).toHaveLength(2));
  expect(importAsset).toHaveBeenCalledOnce();
  expect(inputs[0]).toMatchObject({ asset_id: "oss:one" });
  expect(inputs[1]).toEqual(inputs[0]);
});

it("does not import on cancellation from the shared audio preview", async () => {
  catalog.mockResolvedValue(shared);
  const { onClose } = show(occupied);
  fireEvent.click(await screen.findByRole("button", { name: "组织共享" }));
  fireEvent.click(await screen.findByTitle("打开资产详情"));
  fireEvent.click(await screen.findByRole("button", { name: "使用此声音" }));
  fireEvent.click(await screen.findByRole("button", { name: "取消" }));
  expect(onClose).toHaveBeenCalledOnce();
  expect(importAsset).not.toHaveBeenCalled();
});

it.each([
  [409, "已撤回或删除"],
  [503, "导入共享音频失败"],
] as const)("explains shared import failure %i", async (status, message) => {
  catalog.mockResolvedValue(shared);
  importAsset.mockRejectedValueOnce(
    Object.assign(new Error("HTTP error"), { status }),
  );
  show();
  fireEvent.click(await screen.findByRole("button", { name: "组织共享" }));
  fireEvent.click(await screen.findByRole("button", { name: "使用此声音" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
});
