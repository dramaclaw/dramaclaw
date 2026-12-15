import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

const readNodeSource = (name: string) =>
  readFileSync(
    resolve(process.cwd(), `src/features/canvas/nodes/${name}.tsx`),
    "utf8",
  );

const readSource = (path: string) =>
  readFileSync(resolve(process.cwd(), path), "utf8");

describe("dynamic workflow node action contract", () => {
  it.each([
    ["TextAnnotationNode", "generate_text"],
    ["ImageGenNode", "generate_image"],
    ["VideoNode", "generate_video"],
    ["AudioNode", "generate_audio"],
    ["VideoComposeNode", "auto_compose_video"],
  ])("keeps %s subscribed to %s", (nodeName, action) => {
    const source = readNodeSource(nodeName);

    expect(source).toContain("subscribeNodeAction");
    expect(source).toContain(action);
    expect(source).toContain("publishNodeActionAccepted");
    expect(source).toContain("publishNodeActionSuccess");
    expect(source).toContain("publishNodeActionError");
  });

  it("keeps offscreen workflow nodes mounted while a run is active", () => {
    const source = readFileSync(
      resolve(process.cwd(), "src/features/canvas/Canvas.tsx"),
      "utf8",
    );

    expect(source).toContain("WORKFLOW_RUN_UPDATED_EVENT");
    expect(source).toContain("onlyRenderVisibleElements={!workflowExecutionActive && !keepAllNodesMounted}");
  });

  it("allows long-running media tasks to finish before timing out", () => {
    const source = readFileSync(
      resolve(process.cwd(), "src/features/freezone/canvasChatCommands.ts"),
      "utf8",
    );

    expect(source).toContain("DEFAULT_NODE_ACTION_TIMEOUT_MS = 30 * 60 * 1000");
  });

  it("reports image node action success only after the generated assets settle", () => {
    const source = readNodeSource("ImageGenNode");

    expect(source).toContain("completionMode: 'completed'");
    expect(source).not.toContain("executionMode === 'single' ? 'submitted' : 'completed'");
  });

  it("persists and reports the durable auto-compose task reference", () => {
    const source = readNodeSource("VideoComposeNode");

    expect(source).toContain("generationTaskDescriptor(ref)");
    expect(source).toContain("task_key: ref.task_key");
    expect(source).toContain("task_type: ref.task_type");
    expect(source).toContain("job_id: ref.job_id");
    expect(source).toContain("resultVideoTaskKey: ref.task_key");
    expect(source).toContain("resultVideoJobId: ref.job_id");
    expect(source).toContain("if (isTaskPollTimeoutError(error))");
    expect(source).toContain("notifyTaskStillRunning(t)");
    const taskCompletion = source.indexOf("await awaitTaskCompletion");
    const projectionRebase = source.indexOf(
      "await reconcileCompletedVideoComposeProjection",
    );
    const localResultPatch = source.indexOf(
      "const store = useCanvasStore.getState()",
      projectionRebase,
    );
    expect(projectionRebase).toBeGreaterThan(taskCompletion);
    expect(localResultPatch).toBeGreaterThan(projectionRebase);
  });

  it("keeps the legacy compose editor as the default and gates local Studio", () => {
    const nodeSource = readNodeSource("VideoComposeNode");
    const shellSource = readSource("src/features/freezone/FreezoneShell.tsx");

    const gate = nodeSource.indexOf("if (openFilmStudioEnabled())");
    const studioRoute = nodeSource.indexOf("writeUrl({ compose: id })", gate);
    const legacyOpen = nodeSource.indexOf("setEditorOpen(true)", studioRoute);
    expect(gate).toBeGreaterThan(-1);
    expect(studioRoute).toBeGreaterThan(gate);
    expect(legacyOpen).toBeGreaterThan(studioRoute);
    expect(nodeSource).toContain("<VideoComposeModal");
    expect(shellSource).toContain(
      "const composeActive = active && openFilmStudioEnabled() && Boolean(composeNodeId)",
    );
  });

  it("compiles catalog-backed image workflow prompts before generation", () => {
    const source = readSource("src/features/canvas/nodes/shared/useImageGenerationForm.ts");

    const requestSource = readSource("src/features/canvas/application/generationRequests/imageGenerationRequest.ts");
    const compile = source.indexOf("await compileWorkflowNodePrompt({");
    const build = source.indexOf("buildImageGenerationRequest(");
    const submit = source.indexOf("await sendGenerationWireRequest");

    expect(compile).toBeGreaterThan(-1);
    expect(build).toBeGreaterThan(compile);
    expect(submit).toBeGreaterThan(build);
    expect(source).toContain("imagePromptCompileMetadataPatch(");
    expect(requestSource).toContain("workflowRecipeCompileMode: mode");
    expect(requestSource).toContain("workflowRecipeCompiledPrompt: prompt");
  });

  it("compiles non-direct speech workflow prompts before TTS submission", () => {
    const source = readSource("src/features/canvas/nodes/useAudioGeneration.ts");
    const speechTextSource = readSource("src/features/canvas/application/audioSpeechText.ts");
    const compile = source.indexOf("await compileWorkflowNodePrompt({");
    const requestSource = readSource("src/features/canvas/application/generationRequests/audioGenerationRequest.ts");
    const build = source.indexOf("buildAudioGenerationRequest(");
    const submit = source.indexOf("await sendGenerationWireRequest");

    expect(compile).toBeGreaterThan(-1);
    expect(build).toBeGreaterThan(compile);
    expect(submit).toBeGreaterThan(build);
    expect(source).toContain("audioPromptCompileMetadataPatch(");
    expect(requestSource).toContain("'drama-shot-voice'");
    expect(requestSource).toContain("resolveSafeSpeechSubmissionText");
    expect(speechTextSource).toContain("compileMode === 'timeout_fallback'");
    expect(speechTextSource).toContain("extractExplicitSpeakableAudioText(compiledPrompt)");
  });

  it("compiles canvas video prompts before building and sending requests", () => {
    const source = readNodeSource("VideoNode");
    const compile = source.indexOf("await compileWorkflowNodePrompt({");
    const build = source.indexOf("buildVideoGenerationRequest(");
    const submit = source.indexOf("await sendGenerationWireRequest");
    expect(compile).toBeGreaterThan(-1);
    expect(build).toBeGreaterThan(compile);
    expect(submit).toBeGreaterThan(build);
    expect(source).toContain("videoPromptCompileMetadataPatch(");
    expect(readSource("src/features/canvas/application/generationRequests/videoGenerationRequest.ts"))
      .toContain("workflowRecipeCompiledPrompt: prompt, prompt");
  });

  it.each([
    ["image edit", "src/features/canvas/nodes/ImageEditNode.tsx", "prompt"],
    ["video generation", "src/features/canvas/nodes/shared/useVideoGenerationForm.ts", "prompt"],
  ])("persists compiled workflow prompts back to %s node prompts", (_label, path, field) => {
    const source = readSource(path);

    expect(source).toContain("workflowRecipeCompiledPrompt: compiledPrompt");
    expect(source).toMatch(
      new RegExp(`workflowRecipeCompiledPrompt:\\s*compiledPrompt,\\s*\\n\\s*${field}:\\s*compiledPrompt`),
    );
  });

  it("persists compiled workflow prompts back to image generation node prompts", () => {
    const source = readSource("src/features/canvas/nodes/shared/useImageGenerationForm.ts");
    const requestSource = readSource("src/features/canvas/application/generationRequests/imageGenerationRequest.ts");

    expect(source).toContain("imagePromptCompileMetadataPatch(");
    expect(requestSource).toMatch(/workflowRecipeCompiledPrompt:\s*prompt,\s*\n\s*prompt,/);
  });

  it("does not persist timeout fallback production instructions as speech text", () => {
    const source = readSource("src/features/canvas/nodes/useAudioGeneration.ts");

    const requestSource = readSource("src/features/canvas/application/generationRequests/audioGenerationRequest.ts");
    expect(source).toContain("audioPromptCompileMetadataPatch(");
    expect(requestSource).toContain("resolveSafeSpeechSubmissionText");
    expect(requestSource).toContain("safeFallbackPrompt: input.fallbackPrompt");
  });
});
