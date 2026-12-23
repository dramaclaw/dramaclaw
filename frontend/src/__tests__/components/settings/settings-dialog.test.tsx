// SPDX-License-Identifier: Elastic-2.0
// Copyright (c) 2026 ClaymoreLab
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "sonner";
import ky from "ky";

import { FreezoneSkillsDialog } from "@/components/settings/freezone-skill-recipe-settings";
import { SettingsDialog } from "@/components/settings/settings-dialog";
import { DEFAULT_MEDIA_STORAGE_SETTINGS, useSettingsStore } from "@/stores/settingsStore";
import { enT, zhT } from "@/__tests__/helpers/i18n-fixtures";

const runtimeState = vi.hoisted(() => ({ isCeRuntime: true }));
const localeState = vi.hoisted(() => ({ language: "zh" }));
const languageMocks = vi.hoisted(() => ({ changeLanguage: vi.fn(), setLanguage: vi.fn() }));
vi.mock("@/stores/app-store", () => ({
  useAppStore: (select: (state: { setLanguage: typeof languageMocks.setLanguage }) => unknown) =>
    select({ setLanguage: languageMocks.setLanguage }),
}));
const modelGatewayMocks = vi.hoisted(() => ({
  config: undefined as Record<string, unknown> | undefined,
  saveAgent: vi.fn(),
  saveBrainClaw: vi.fn(),
  saveMediaRelay: vi.fn(),
  setCustomLlmMode: vi.fn(),
}));
const freezoneAgentConfigMocks = vi.hoisted(() => ({
  delete: vi.fn(),
  exportBundle: vi.fn(),
  installBundle: vi.fn(),
  items: [] as Array<Record<string, unknown>>,
  itemsByKind: {} as Record<string, Array<Record<string, unknown>>>,
  refetch: vi.fn(),
  save: vi.fn(),
}));

vi.mock("@/lib/runtime-config", () => ({
  isCeRuntime: () => runtimeState.isCeRuntime,
  libraryOssEnabled: () => false,
}));

vi.mock("@/lib/queries/freezone-agent-config", () => ({
  useFreezoneAgentConfigItems: (kind: string) => {
    const scopedItems = freezoneAgentConfigMocks.itemsByKind[kind];
    return {
      data: scopedItems ?? freezoneAgentConfigMocks.items,
      isLoading: false,
      isError: false,
      isFetching: false,
      refetch: freezoneAgentConfigMocks.refetch,
    };
  },
  useSaveFreezoneAgentConfigItem: () => ({
    mutateAsync: freezoneAgentConfigMocks.save,
    isPending: false,
  }),
  useDeleteFreezoneAgentConfigItem: () => ({
    mutateAsync: freezoneAgentConfigMocks.delete,
    isPending: false,
  }),
  useInstallFreezoneAgentBundle: () => ({
    mutateAsync: freezoneAgentConfigMocks.installBundle,
    isPending: false,
  }),
  useExportFreezoneAgentBundle: () => ({
    mutateAsync: freezoneAgentConfigMocks.exportBundle,
    isPending: false,
  }),
}));

vi.mock("@/lib/queries/model-gateway", () => ({
  useModelGatewayConfig: () => ({
    data: modelGatewayMocks.config ? { data: modelGatewayMocks.config } : undefined,
    isLoading: false,
  }),
  useOfficialMediaCatalogStatus: () => ({ data: undefined, isLoading: false }),
  useSaveOfficialMediaCatalogPreferences: () => ({
    mutateAsync: vi.fn(),
    isPending: false,
  }),
  useCheckOfficialMediaCatalog: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useNewApiChannelTypes: () => ({ data: undefined, isLoading: false }),
  useEnableOfficial: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useEnableCustom: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useEnableHybrid: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useEnableBrainClaw: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveOfficialConfig: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveAgentLlmConfig: () => ({
    mutateAsync: modelGatewayMocks.saveAgent,
    isPending: false,
  }),
  useSaveBrainClawConfig: () => ({
    mutateAsync: modelGatewayMocks.saveBrainClaw,
    isPending: false,
  }),
  useSetCustomLlmMode: () => ({
    mutateAsync: modelGatewayMocks.setCustomLlmMode,
    isPending: false,
  }),
  useInitCustomNewApi: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveCustomChannel: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveCustomChannelsBatch: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveEmbeddingModel: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveMediaModels: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveProviderChannels: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useSaveMediaRelayConfig: () => ({
    mutateAsync: modelGatewayMocks.saveMediaRelay,
    isPending: false,
  }),
  useSyncProviderChannel: () => ({ mutateAsync: vi.fn(), isPending: false }),
  useChannelModels: () => ({
    data: undefined,
    isFetching: false,
    isError: false,
    refetch: vi.fn(),
  }),
}));

vi.mock("sonner", () => ({
  toast: {
    error: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
  },
}));

vi.mock("react-i18next", async () => {
  const { zhT } = await import("@/__tests__/helpers/i18n-fixtures");
  return {
  useTranslation: () => ({
    i18n: { resolvedLanguage: "en", changeLanguage: languageMocks.changeLanguage },
    t: (
      key: string,
      options?: {
        defaultValue?: string;
        count?: number;
        exclusiveCount?: number;
        id?: string;
        page?: string;
        selectedCount?: number;
        sharedCount?: number;
      },
    ) =>
      key.startsWith("settings.mediaStorage.errors.")
        ? (localeState.language === "en" ? enT : zhT)(key, options)
        : ({
        "settings.title": "功能设置",
        "header.account.changeAvatar": "更换头像",
        "header.account.changePassword": "修改密码",
        "header.account.setPassword": "设置密码",
        "header.account.selectLanguage": "选择语言",
        "header.account.languageChinese": "中文",
        "header.account.languageEnglish": "English",
        "header.account.languageVietnamese": "Tiếng Việt",
        "header.account.languagePortuguese": "Português",
        "header.account.languageBurmese": "မြန်မာဘာသာ",
        "header.account.languageKorean": "한국어",
        "settings.close": "关闭",
        "settings.navigationLabel": "设置导航",
        "settings.pages.models": "模型配置",
        "settings.pages.storage": "媒体存储",
        "settings.pages.freezoneSkills": "虾画 Skills",
        "settings.pages.freezoneRecipes": "虾画 Recipes",
        "settings.statusConfigured": `${options?.page ?? ""}已配置`,
        "settings.statusNotConfigured": `${options?.page ?? ""}未配置`,
        "settings.modelConfig.title": "模型配置",
        "settings.modelConfig.description": "选择模型网关渠道",
        "settings.modelConfig.gatewayWarningIconLabel": "模型网关未配置",
        "settings.modelConfig.gatewayNotConfiguredImpact": "模型网关未配置",
        "settings.modelConfig.modes.official": "官方渠道",
        "settings.modelConfig.modes.custom": "自定义 NewAPI",
        "settings.modelConfig.official.description": "官方渠道说明",
        "settings.modelConfig.official.registerLink": "注册",
        "settings.modelConfig.official.save": "保存并启用",
        "settings.modelConfig.brainclaw.tab": "虾驿 BrainClaw（推荐）",
        "settings.modelConfig.brainclaw.advancedTab": "高级自定义",
        "settings.modelConfig.brainclaw.title": "虾脑 BrainClaw（推荐）",
        "settings.modelConfig.brainclaw.description": "虾脑仅通过虾驿提供",
        "settings.modelConfig.brainclaw.model": "固定模型",
        "settings.modelConfig.brainclaw.save": "保存并启用 BrainClaw",
        "settings.modelConfig.agent.title": "Agent 模型",
        "settings.modelConfig.agent.description": "Agent 模型说明",
        "settings.modelConfig.agent.inherit": "跟随当前渠道",
        "settings.modelConfig.agent.thirdParty": "第三方",
        "settings.modelConfig.agent.model": "模型名称",
        "settings.modelConfig.agent.thirdPartyHint": "需要兼容 Responses API",
        "settings.modelConfig.agent.save": "保存 Agent 配置",
        "settings.modelConfig.agent.saved": "Agent 模型配置已保存",
        "settings.modelConfig.featureModels.title": "业务模型映射",
        "settings.modelConfig.embeddingModel.title": "Embedding 模型",
        "settings.modelConfig.mediaModels.title": "媒体模型",
        "settings.modelConfig.fields.gatewayBaseUrl": "网关地址",
        "settings.modelConfig.fields.apiKey": "API Key",
        "settings.mediaStorage.title": "图床 / 媒体存储",
        "settings.mediaStorage.description": "媒体存储说明",
        "settings.freezoneCatalog.skills.description": "管理 Agent 可直接使用的技能。",
        "settings.freezoneCatalog.recipes.description": "维护 Skill 可调用的底层 Recipes，通常用于调试或内置能力管理。",
        "settings.freezoneCatalog.searchSkills": "搜索 Skill",
        "settings.freezoneCatalog.searchRecipes": "搜索 Recipe",
        "settings.freezoneCatalog.emptySkills": "暂无虾画 Skills",
        "settings.freezoneCatalog.emptyRecipes": "暂无虾画 Recipes",
        "settings.freezoneCatalog.emptyDescription": "当前还没有配置项。",
        "settings.freezoneCatalog.loading": "加载中…",
        "settings.freezoneCatalog.retry": "重试",
        "settings.freezoneCatalog.saved": "虾画配置已保存",
        "settings.freezoneCatalog.saveFailed": "保存失败，请检查配置内容",
        "settings.freezoneCatalog.deleted": "虾画配置已删除",
        "settings.freezoneCatalog.deleteFailed": "删除失败，请重试",
        "settings.freezoneCatalog.deleteSelected": "删除选中",
        "settings.freezoneCatalog.deleteSkillDialog.title": "删除 Skill",
        "settings.freezoneCatalog.deleteSkillDialog.description": `确定要删除「${options?.id ?? ""}」吗？`,
        "settings.freezoneCatalog.deleteSkillDialog.recipeHint": `这个 Skill 使用了 ${options?.count ?? 0} 个能力模块，其中 ${options?.exclusiveCount ?? 0} 个仅当前 Skill 使用，${options?.sharedCount ?? 0} 个也被其他 Skill 使用。`,
        "settings.freezoneCatalog.deleteSkillDialog.exclusiveRecipes": "可随 Skill 一起删除",
        "settings.freezoneCatalog.deleteSkillDialog.sharedRecipes": "共享模块会保留",
        "settings.freezoneCatalog.deleteSkillDialog.cancel": "取消",
        "settings.freezoneCatalog.deleteSkillDialog.deleteSkillOnly": "只删除 Skill",
        "settings.freezoneCatalog.deleteSkillDialog.deleteWithRecipes": "删除 Skill 和独占模块",
        "settings.freezoneCatalog.exported": "虾画配置已导出",
        "settings.freezoneCatalog.imported": "虾画配置已导入",
        "settings.freezoneCatalog.importFailed": "导入失败，请选择有效的 JSON 文件",
        "settings.freezoneCatalog.toggleEnabled": `切换 ${options?.id ?? ""} 启用状态`,
        "settings.freezoneCatalog.editItem": `编辑 ${options?.id ?? ""}`,
        "settings.freezoneCatalog.deleteItem": `删除 ${options?.id ?? ""}`,
        "settings.freezoneCatalog.refresh": "刷新",
        "settings.freezoneCatalog.advancedManagement": "高级管理",
        "settings.freezoneCatalog.backToSkills": "返回 Skills",
        "settings.freezoneCatalog.import": "导入",
        "settings.freezoneCatalog.importBundle": "导入 Skill",
        "settings.freezoneCatalog.export": "导出",
        "settings.freezoneCatalog.exportBundle": "导出 Skill",
        "settings.freezoneCatalog.community.filters.all": "全部",
        "settings.freezoneCatalog.new": "新增",
        "settings.freezoneCatalog.selectAll": "全选",
        "settings.freezoneCatalog.backToTop": "顶部",
        "settings.freezoneCatalog.readOnly": "只读",
        "settings.freezoneCatalog.builtIn": "内置",
        "settings.freezoneCatalog.customized": "已定制",
        "settings.freezoneCatalog.customizedShort": "定制",
        "settings.freezoneCatalog.skillsCount": `共 ${options?.count ?? 0} 项`,
        "settings.freezoneCatalog.recipesCount": `共 ${options?.count ?? 0} 项`,
        "settings.freezoneCatalog.selectedItemsCount": `已选 ${options?.count ?? 0} 项`,
        "settings.freezoneCatalog.recipesPendingTitle": "Recipe 配置入口已预留",
        "settings.freezoneCatalog.recipesPendingDescription": "等待后端 Recipe catalog 接入后，这里会展示和编辑虾画 Recipes。",
        "settings.freezoneCatalog.newSkill.title": "新增 Skill",
        "settings.freezoneCatalog.newSkill.editTitle": "编辑 Skill",
        "settings.freezoneCatalog.newSkill.cancel": "取消",
        "settings.freezoneCatalog.newSkill.save": "保存",
        "settings.freezoneCatalog.newSkill.id": "ID",
        "settings.freezoneCatalog.newSkill.idHint": "仅允许 a-z、0-9、-、_",
        "settings.freezoneCatalog.newSkill.name": "名称",
        "settings.freezoneCatalog.newSkill.namePlaceholder": "如：品牌视频 Skill",
        "settings.freezoneCatalog.newSkill.category": "分类",
        "settings.freezoneCatalog.newSkill.description": "适用说明",
        "settings.freezoneCatalog.newSkill.descriptionPlaceholder": "适用场景描述",
        "settings.freezoneCatalog.newSkill.triggerTitle": "触发条件",
        "settings.freezoneCatalog.newSkill.triggerDescription": "定义哪些关键词或节点类型会激活此 Skill",
        "settings.freezoneCatalog.newSkill.keywords": "触发关键词",
        "settings.freezoneCatalog.newSkill.keywordsPlaceholder": "输入关键词",
        "settings.freezoneCatalog.newSkill.keywordsHint": "支持权重",
        "settings.freezoneCatalog.newSkill.nodeScopes": "节点类型",
        "settings.freezoneCatalog.newSkill.nodeScopesPlaceholder": "textGeneration / imageGeneration / videoGeneration / audioGeneration",
        "settings.freezoneCatalog.newSkill.workflow2Title": "工作流设置",
        "settings.freezoneCatalog.newSkill.workflow2Description": "工作流字段",
        "settings.freezoneCatalog.newSkill.schemaVersion": "Schema 版本",
        "settings.freezoneCatalog.newSkill.version": "版本",
        "settings.freezoneCatalog.newSkill.allowedRecipeIds": "关联 Recipes",
        "settings.freezoneCatalog.newSkill.allowedRecipeIdsPlaceholder": "输入 Recipe ID",
        "settings.freezoneCatalog.newSkill.allowedRecipeIdsHint": "动态规划时使用",
        "settings.freezoneCatalog.newSkill.inputParameters": "开始前选项",
        "settings.freezoneCatalog.newSkill.inputParametersEmpty": "没有选项",
        "settings.freezoneCatalog.newSkill.inputParameterRequired": "必填",
        "settings.freezoneCatalog.newSkill.inputParameterDefault": "默认",
        "settings.freezoneCatalog.newSkill.inputParameterOptions": `${options?.count ?? 0} 个选项`,
        "settings.freezoneCatalog.newSkill.inputParameterOptionList": "选项列表",
        "settings.freezoneCatalog.newSkill.addInputParameter": "新增选项",
        "settings.freezoneCatalog.newSkill.deleteInputParameter": "删除选项",
        "settings.freezoneCatalog.newSkill.inputParameterId": "参数 ID",
        "settings.freezoneCatalog.newSkill.inputParameterIdPlaceholder": "如 total_duration",
        "settings.freezoneCatalog.newSkill.inputParameterLabel": "显示名称",
        "settings.freezoneCatalog.newSkill.inputParameterLabelPlaceholder": "如 目标时长",
        "settings.freezoneCatalog.newSkill.inputParameterType": "类型",
        "settings.freezoneCatalog.newSkill.inputParameterDefaultPlaceholder": "如 15s",
        "settings.freezoneCatalog.newSkill.inputParameterOptionsPlaceholder": "一行一个选项",
        "settings.freezoneCatalog.newSkill.inputParameterTypes.single_select": "单选",
        "settings.freezoneCatalog.newSkill.inputParameterTypes.multi_select": "多选",
        "settings.freezoneCatalog.newSkill.inputParameterTypes.text": "文本",
        "settings.freezoneCatalog.newSkill.inputParameterTypes.number": "数字",
        "settings.freezoneCatalog.newSkill.inputParameterTypes.boolean": "开关",
        "settings.freezoneCatalog.newSkill.inputParametersPlaceholder": "[]",
        "settings.freezoneCatalog.newSkill.planningTitle": "规则配置",
        "settings.freezoneCatalog.newSkill.planningDescription": "规则策略",
        "settings.freezoneCatalog.newSkill.planningNotes": "规划器提示词",
        "settings.freezoneCatalog.newSkill.planningNotesPlaceholder": "规划提示...",
        "settings.freezoneCatalog.newSkill.promptGuide": "提示词风格",
        "settings.freezoneCatalog.newSkill.promptGuidePlaceholder": "风格指引...",
        "settings.freezoneCatalog.newSkill.conductRules": "行为规则",
        "settings.freezoneCatalog.newSkill.conductRulesPlaceholder": "行为规则...",
        "settings.freezoneCatalog.newSkill.aspectPresets": "默认画幅",
        "settings.freezoneCatalog.newSkill.modelNamePlaceholder": "任务类型",
        "settings.freezoneCatalog.newSkill.ratioPlaceholder": "比例",
        "settings.freezoneCatalog.newSkill.ratioLabel": "比例",
        "settings.freezoneCatalog.newSkill.ratioSelectPlaceholder": "选择比例",
        "settings.freezoneCatalog.newSkill.modelHints": "模型偏好",
        "settings.freezoneCatalog.newSkill.taskTypeLabel": "任务类型",
        "settings.freezoneCatalog.newSkill.taskTypePlaceholder": "选择类型",
        "settings.freezoneCatalog.newSkill.modelSelectLabel": "模型名称",
        "settings.freezoneCatalog.newSkill.modelSelectPlaceholder": "选择模型",
        "settings.freezoneCatalog.newSkill.modelLoading": "模型加载中…",
        "settings.freezoneCatalog.newSkill.evaluationTitle": "评估规则",
        "settings.freezoneCatalog.newSkill.evaluationDescription": "评分标准",
        "settings.freezoneCatalog.newSkill.qualityThreshold": "通过分数",
        "settings.freezoneCatalog.newSkill.qualityThresholdPlaceholder": "如：7",
        "settings.freezoneCatalog.newSkill.domainConstraints": "领域规则",
        "settings.freezoneCatalog.newSkill.domainConstraintsPlaceholder": "输入规则",
        "settings.freezoneCatalog.newSkill.ratingBands": "评分锚点",
        "settings.freezoneCatalog.newSkill.visualReviewItems": "视觉评估维度",
        "settings.freezoneCatalog.newSkill.textReviewItems": "文本评估维度",
        "settings.freezoneCatalog.newSkill.add": "添加",
        "settings.freezoneCatalog.newSkill.addRatingBand": "添加锚点",
        "settings.freezoneCatalog.newSkill.addDimension": "添加维度",
        "settings.freezoneCatalog.newSkill.dimensionNamePlaceholder": "维度名称",
        "settings.freezoneCatalog.newSkill.dimensionDescriptionPlaceholder": "维度描述",
        "settings.freezoneCatalog.newSkill.dimensionWeight": "权重",
        "settings.freezoneCatalog.newSkill.dimensionWeightPlaceholder": "1",
        "settings.freezoneCatalog.newSkill.dimensionWeightHint": "所有权重之和建议为 1.0",
        "settings.freezoneCatalog.newSkill.removeDimension": "删除评估维度",
        "settings.freezoneCatalog.newSkill.ratingBandScorePlaceholder": "0",
        "settings.freezoneCatalog.newSkill.ratingBandDescriptionPlaceholder": "该分数段的描述",
        "settings.freezoneCatalog.newSkill.removeRatingBand": "删除评分锚点",
        "settings.freezoneCatalog.viewRawJson": "查看原始 JSON",
        "settings.freezoneCatalog.newSkill.collapseRawJson": "收起原始 JSON",
        "settings.freezoneCatalog.newSkill.rawJsonAria": "原始 JSON",
        "settings.freezoneCatalog.newSkill.rawJsonSyncHint": "当前 JSON 根据上方表单字段自动生成",
        "settings.freezoneCatalog.newSkill.copyRawJson": "复制 JSON",
        "settings.freezoneCatalog.newSkill.rawJsonCopied": "Skill JSON 已复制",
        "settings.freezoneCatalog.newSkill.rawJsonCopyFailed": "复制失败，请手动复制",
        "settings.freezoneCatalog.newRecipe.title": "新增 Recipe",
        "settings.freezoneCatalog.newRecipe.close": "关闭新增 Recipe",
        "settings.freezoneCatalog.newRecipe.cancel": "取消",
        "settings.freezoneCatalog.newRecipe.save": "保存",
        "settings.freezoneCatalog.newRecipe.id": "ID",
        "settings.freezoneCatalog.newRecipe.idHint": "仅允许 a-z、0-9、-、_ 字符",
        "settings.freezoneCatalog.newRecipe.name": "名称",
        "settings.freezoneCatalog.newRecipe.namePlaceholder": "如：电商广告图增强",
        "settings.freezoneCatalog.newRecipe.outputKind": "生成类型",
        "settings.freezoneCatalog.newRecipe.outputKinds.image": "图片",
        "settings.freezoneCatalog.newRecipe.outputKinds.video": "视频",
        "settings.freezoneCatalog.newRecipe.outputKinds.audio": "音频",
        "settings.freezoneCatalog.newRecipe.outputKinds.text": "文本",
        "settings.freezoneCatalog.newRecipe.actionKeys": "操作标识",
        "settings.freezoneCatalog.newRecipe.actionKeysPlaceholder": "输入后按 Enter 或逗号确认",
        "settings.freezoneCatalog.newRecipe.actionKeysHint": "Agent 规划时用于匹配此 Recipe 的操作类型标识符",
        "settings.freezoneCatalog.newRecipe.system_prompt": "System Prompt",
        "settings.freezoneCatalog.newRecipe.system_promptPlaceholder": "用于增强生成提示词的系统指令...",
        "settings.freezoneCatalog.newRecipe.mustHaveItems": "必需元素",
        "settings.freezoneCatalog.newRecipe.mustHaveItemsPlaceholder": "输入后按 Enter 或逗号确认",
        "settings.freezoneCatalog.newRecipe.mustHaveItemsHint": "生成结果必须包含的关键要素",
        "settings.freezoneCatalog.newRecipe.planningPrompt": "规划器提示词",
        "settings.freezoneCatalog.newRecipe.planningPromptPlaceholder": "给规划器的简短提示（~30字）",
        "settings.freezoneCatalog.newRecipe.resultSummary": "输出概述",
        "settings.freezoneCatalog.newRecipe.resultSummaryPlaceholder": "产出特征描述（~50字）",
        "settings.freezoneCatalog.newRecipe.sourceMediaRequired": "需要上游素材输入",
        "settings.freezoneCatalog.newRecipe.sourceMediaRequiredHint": "启用后此 Recipe 需要图片/视频等输入",
        "settings.freezoneCatalog.newRecipe.forceEnhancement": "跳过详细度检查",
        "settings.freezoneCatalog.newRecipe.forceEnhancementHint": "强制进入增强流程，忽略“已足够详细”判断",
        "settings.freezoneCatalog.newRecipe.collapseRawJson": "收起原始 JSON",
        "settings.freezoneCatalog.newRecipe.rawJsonAria": "Recipe 原始 JSON",
        "settings.freezoneCatalog.newRecipe.rawJsonSyncHint": "当前 JSON 根据上方表单字段自动生成",
        "settings.freezoneCatalog.newRecipe.copyRawJson": "复制 JSON",
        "settings.freezoneCatalog.newRecipe.rawJsonCopied": "Recipe JSON 已复制",
        "settings.freezoneCatalog.newRecipe.rawJsonCopyFailed": "复制失败，请手动复制",
      })[key] ?? zhT(key, options),
  }),
  };
});

function renderSettingsDialog(
  account?: Parameters<typeof SettingsDialog>[0]["account"],
  onOpenChange = vi.fn(),
  initialPage?: Parameters<typeof SettingsDialog>[0]["initialPage"],
) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <SettingsDialog open onOpenChange={onOpenChange} initialPage={initialPage} account={account} />
    </QueryClientProvider>,
  );
}

function renderSkillsDialog(initialKind: "skills" | "recipes" = "skills") {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <FreezoneSkillsDialog initialKind={initialKind} onClose={vi.fn()} />
    </QueryClientProvider>,
  );
}

function openRecipesManagement() {
  fireEvent.click(screen.getByRole("button", { name: "高级管理" }));
}

beforeEach(() => {
  useSettingsStore.setState({ mediaStorage: structuredClone(DEFAULT_MEDIA_STORAGE_SETTINGS) });
  runtimeState.isCeRuntime = true;
  localeState.language = "zh";
  modelGatewayMocks.config = undefined;
  modelGatewayMocks.saveAgent.mockReset();
  modelGatewayMocks.saveBrainClaw.mockReset();
  modelGatewayMocks.saveMediaRelay.mockReset();
  vi.mocked(toast.error).mockClear();
  vi.mocked(toast.success).mockClear();
  modelGatewayMocks.setCustomLlmMode.mockReset();
  modelGatewayMocks.setCustomLlmMode.mockResolvedValue({ ok: true });
  freezoneAgentConfigMocks.delete.mockReset();
  freezoneAgentConfigMocks.exportBundle.mockReset();
  freezoneAgentConfigMocks.installBundle.mockReset();
  freezoneAgentConfigMocks.items = [];
  freezoneAgentConfigMocks.itemsByKind = {};
  freezoneAgentConfigMocks.refetch.mockReset();
  freezoneAgentConfigMocks.save.mockReset();
  freezoneAgentConfigMocks.exportBundle.mockImplementation(
    async ({ bundle }: { bundle: Record<string, unknown> }) => bundle,
  );
  freezoneAgentConfigMocks.installBundle.mockResolvedValue({
    bundle_id: "test-bundle",
    installed_skill: "test-skill",
    installed_recipes: [],
  });
});

describe("SettingsDialog pages", () => {
  it("saves S3 configuration without sending OSS credential drafts", async () => {
    useSettingsStore.getState().updateAliyunOssStorageConfig({
      accessKeyId: "oss-draft-key", accessKeySecret: "oss-draft-secret",
    });
    modelGatewayMocks.saveMediaRelay.mockResolvedValue({ ok: true });
    renderSettingsDialog();
    fireEvent.click(screen.getByRole("button", { name: /媒体存储/ }));
    fireEvent.click(screen.getByRole("tab", { name: zhT("settings.mediaStorage.providerS3") }));
    fireEvent.change(screen.getByLabelText(zhT("settings.mediaStorage.fields.endpoint")), { target: { value: "http://localhost:9000" } });
    fireEvent.change(screen.getByLabelText(zhT("settings.mediaStorage.fields.bucket")), { target: { value: "media" } });
    fireEvent.change(screen.getByLabelText(zhT("settings.mediaStorage.fields.accessKeyId")), { target: { value: "s3-draft-key" } });
    fireEvent.change(screen.getByLabelText(zhT("settings.mediaStorage.fields.accessKeySecret")), { target: { value: "s3-draft-secret" } });
    fireEvent.click(screen.getByRole("checkbox", { name: zhT("settings.mediaStorage.fields.pathStyle") }));
    fireEvent.click(screen.getByRole("button", { name: zhT("settings.mediaStorage.saveS3") }));
    await waitFor(() => expect(modelGatewayMocks.saveMediaRelay).toHaveBeenCalledWith({
      provider: "s3", ttlSeconds: 1800, s3Endpoint: "http://localhost:9000", s3Bucket: "media",
      s3Region: "us-east-1", s3PathStyle: true,
      s3AccessKeyId: "s3-draft-key", s3AccessKeySecret: "s3-draft-secret",
    }));
    await waitFor(() => expect(useSettingsStore.getState().mediaStorage.s3.accessKeySecret).toBe(""));
    expect(toast.success).toHaveBeenCalledWith(zhT("settings.mediaStorage.s3SaveSuccess"));
    expect(localStorage.getItem("settings-storage")).not.toContain("draft-secret");
  });

  it("loads saved S3 fields and omits unchanged credentials", async () => {
    modelGatewayMocks.config = {
      mode: "official",
      effective: { source: "official", configured: false },
      llmEffective: { configured: false },
      official: { configured: false },
      custom: { configured: false },
      mediaRelay: {
      provider: "s3", configured: true, ttlSeconds: 7200, source: "database",
      s3Endpoint: "https://storage.test", s3Bucket: "media", s3Region: "auto", s3PathStyle: true,
      s3AccessKeyIdPreview: "save...dkey", s3AccessKeySecretPreview: "save...cret",
    } };
    modelGatewayMocks.saveMediaRelay.mockResolvedValue({ ok: true });
    renderSettingsDialog();
    fireEvent.click(screen.getByRole("button", { name: /媒体存储/ }));
    expect(screen.getByRole("tab", { name: zhT("settings.mediaStorage.providerS3") })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByLabelText(zhT("settings.mediaStorage.fields.region"))).toHaveValue("auto");
    fireEvent.click(screen.getByRole("button", { name: zhT("settings.mediaStorage.saveS3") }));
    await waitFor(() => expect(modelGatewayMocks.saveMediaRelay).toHaveBeenCalledWith({
      provider: "s3", ttlSeconds: 7200, s3Endpoint: "https://storage.test", s3Bucket: "media",
      s3Region: "auto", s3PathStyle: true,
    }));
  });

  it("rejects S3 TTL above seven days without saving", () => {
    renderSettingsDialog();
    fireEvent.click(screen.getByRole("button", { name: /媒体存储/ }));
    fireEvent.click(screen.getByRole("tab", { name: zhT("settings.mediaStorage.providerS3") }));
    fireEvent.change(screen.getByLabelText(zhT("settings.mediaStorage.fields.ttlSeconds")), { target: { value: "604801" } });
    fireEvent.click(screen.getByRole("button", { name: zhT("settings.mediaStorage.saveS3") }));
    expect(modelGatewayMocks.saveMediaRelay).not.toHaveBeenCalled();
    expect(toast.error).toHaveBeenCalledWith(zhT("settings.mediaStorage.validation.s3TtlSeconds"));
  });

  it.each([
    {
      language: "en",
      expected: "MEDIA_STORAGE_ACCESS_DENIED: Media storage access denied. Check your credentials and upload/read permissions.",
    },
    {
      language: "zh",
      expected: "MEDIA_STORAGE_ACCESS_DENIED: 媒体存储拒绝访问，请检查凭据及上传、读取权限。",
    },
  ])("shows the $language storage error after Ky consumes the HTTP response", async ({ language, expected }) => {
    localeState.language = language;
    const detail = "MEDIA_STORAGE_ACCESS_DENIED: 媒体存储拒绝访问";
    let requestError: unknown;
    try {
      await ky
        .post("https://storage.example.test/config", {
          retry: 0,
          fetch: async () =>
            new Response(JSON.stringify({ detail }), {
              status: 400,
              headers: { "content-type": "application/json" },
            }),
        })
        .json();
    } catch (error) {
      requestError = error;
    }
    expect(requestError).toMatchObject({
      data: { detail },
      response: { bodyUsed: true },
    });
    modelGatewayMocks.saveMediaRelay.mockRejectedValue(requestError);

    renderSettingsDialog();
    fireEvent.click(screen.getByRole("button", { name: /媒体存储/ }));
    fireEvent.click(
      screen.getByRole("tab", {
        name: zhT("settings.mediaStorage.providerAliyunOss"),
      }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: zhT("settings.mediaStorage.save") }),
    );

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expected));
    expect(modelGatewayMocks.saveMediaRelay).toHaveBeenCalledWith(
      expect.objectContaining({ provider: "aliyun_oss" }),
    );
    expect(toast.success).not.toHaveBeenCalled();
  });

  it.each([
    ["MEDIA_STORAGE_TIMEOUT", "Media storage connection timed out. Check your network and try again."],
    ["MEDIA_STORAGE_AUTH_INVALID", "Media storage credentials are invalid. Check your AccessKey / API Key."],
    ["MEDIA_STORAGE_ACCESS_DENIED", "Media storage access denied. Check your credentials and upload/read permissions."],
    ["MEDIA_STORAGE_TARGET_INVALID", "Media storage destination is unavailable. Check the bucket, endpoint, or folder."],
    ["MEDIA_STORAGE_CONFIG_INVALID", "Media storage configuration is incomplete or the upload failed. Check the selected storage settings."],
    ["MEDIA_STORAGE_UNAVAILABLE", "Media storage read/write verification failed. Check your connection and settings, then try again."],
    ["MEDIA_STORAGE_READ_MISMATCH", "Media storage read verification failed. Check the storage access settings."],
  ])("translates %s in failed save responses", async (code, message) => {
    localeState.language = "en";
    modelGatewayMocks.saveMediaRelay.mockResolvedValue({
      ok: false,
      error: `${code}: 后端中文错误`,
    });
    renderSettingsDialog();
    fireEvent.click(screen.getByRole("button", { name: /媒体存储/ }));
    fireEvent.click(
      screen.getByRole("tab", {
        name: zhT("settings.mediaStorage.providerAliyunOss"),
      }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: zhT("settings.mediaStorage.save") }),
    );

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(`${code}: ${message}`));
    expect(toast.success).not.toHaveBeenCalled();
  });

  it.each([
    {
      name: "parsed text payload",
      error: () => ({ data: "  Storage unavailable  " }),
      expected: "Storage unavailable",
    },
    {
      name: "unknown storage error code",
      error: () => ({ data: { detail: "MEDIA_STORAGE_NEW_ERROR: Original error" } }),
      expected: "MEDIA_STORAGE_NEW_ERROR: Original error",
    },
    {
      name: "unconsumed legacy response",
      error: () => ({
        response: new Response(JSON.stringify({ detail: "Legacy storage error" })),
      }),
      expected: "Legacy storage error",
    },
    {
      name: "consumed response without parsed data",
      error: async () => {
        const response = new Response("unavailable");
        await response.text();
        return { response, message: "Storage request failed" };
      },
      expected: "Storage request failed",
    },
    {
      name: "synchronous response cloning failure",
      error: () => ({
        response: {
          bodyUsed: false,
          clone: () => {
            throw new TypeError("Cannot clone response");
          },
        },
        message: "Storage request failed",
      }),
      expected: "Storage request failed",
    },
    {
      name: "missing error details",
      error: () => ({}),
      expected: zhT("settings.mediaStorage.saveFailed"),
    },
  ])("shows a storage save error for $name", async ({ error, expected }) => {
    modelGatewayMocks.saveMediaRelay.mockRejectedValue(await error());
    renderSettingsDialog();
    fireEvent.click(screen.getByRole("button", { name: /媒体存储/ }));
    fireEvent.click(
      screen.getByRole("tab", {
        name: zhT("settings.mediaStorage.providerAliyunOss"),
      }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: zhT("settings.mediaStorage.save") }),
    );

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith(expected));
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("opens directly on a requested Skill catalog", () => {
    renderSkillsDialog("recipes");

    expect(screen.getByRole("dialog")).toHaveAccessibleName("虾画 Recipes");
    expect(screen.getByText("暂无虾画 Recipes")).toBeInTheDocument();
  });

  it("keeps account forms and language in the settings dialog", () => {
    runtimeState.isCeRuntime = false;
    renderSettingsDialog({ avatarInitial: "A", displayName: "Admin", passwordConfigured: true, onPasswordChanged: vi.fn() });
    expect(screen.getByRole("dialog")).toHaveAccessibleName("功能设置");
    fireEvent.click(screen.getByRole("button", { name: "更换头像" }));
    expect(document.querySelector('input[type="file"]')).not.toBeNull();
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "修改密码" }));
    expect(screen.getByLabelText(zhT("header.account.passwordDialog.current"))).toBeInTheDocument();
    expect(document.querySelector('input[type="file"]')).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "选择语言" }));
    fireEvent.click(screen.getByRole("button", { name: "中文" }));
    expect(languageMocks.changeLanguage).toHaveBeenCalledWith("zh");
    expect(languageMocks.setLanguage).toHaveBeenCalledWith("zh");
    fireEvent.click(screen.getByRole("button", { name: "Português" }));
    expect(languageMocks.changeLanguage).toHaveBeenCalledWith("pt");
    expect(languageMocks.setLanguage).toHaveBeenCalledWith("pt");
    fireEvent.click(screen.getByRole("button", { name: "မြန်မာဘာသာ" }));
    expect(languageMocks.changeLanguage).toHaveBeenCalledWith("my");
    expect(languageMocks.setLanguage).toHaveBeenCalledWith("my");
    fireEvent.click(screen.getByRole("button", { name: "한국어" }));
    expect(languageMocks.changeLanguage).toHaveBeenCalledWith("ko");
    expect(languageMocks.setLanguage).toHaveBeenCalledWith("ko");
    expect(screen.queryByRole("button", { name: "虾画 Skills" })).not.toBeInTheDocument();
  });

  it("keeps local settings available without offering an account password action", () => {
    renderSettingsDialog({ avatarInitial: "L", displayName: "Local", passwordConfigured: true });
    expect(screen.queryByRole("button", { name: "修改密码" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "更换头像" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "选择语言" })).toBeInTheDocument();
  });

  it("does not expose the avatar upload form through a direct CE settings page", () => {
    renderSettingsDialog(
      { avatarInitial: "L", displayName: "Local", passwordConfigured: true },
      vi.fn(),
      "avatar",
    );
    expect(screen.queryByRole("button", { name: "更换头像" })).not.toBeInTheDocument();
    expect(document.querySelector('input[type="file"]')).toBeNull();
    expect(screen.getByRole("button", { name: /模型配置/ })).toHaveAttribute("aria-current", "page");
    fireEvent.click(screen.getByRole("button", { name: "选择语言" }));
    expect(screen.getByRole("button", { name: "Português" })).toBeInTheDocument();
  });

  it("keeps direct avatar settings available in EE", () => {
    runtimeState.isCeRuntime = false;
    renderSettingsDialog(
      { avatarInitial: "A", displayName: "Admin", passwordConfigured: true },
      vi.fn(),
      "avatar",
    );
    expect(screen.getByRole("button", { name: "更换头像" })).toHaveAttribute("aria-current", "page");
    expect(document.querySelector('input[type="file"]')).not.toBeNull();
  });

  it("locks navigation while saving a password and clears secrets when leaving the form", async () => {
    let finish!: (response: Response) => void;
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise<Response>((resolve) => { finish = resolve; }));
    const onOpenChange = vi.fn();
    const onPasswordChanged = vi.fn();
    renderSettingsDialog({ avatarInitial: "A", displayName: "Admin", passwordConfigured: true, onPasswordChanged }, onOpenChange);
    fireEvent.click(screen.getByRole("button", { name: "修改密码" }));
    fireEvent.change(screen.getByLabelText(zhT("header.account.passwordDialog.current")), { target: { value: "old-password" } });
    fireEvent.change(screen.getByLabelText(zhT("header.account.passwordDialog.new")), { target: { value: "new-password" } });
    fireEvent.change(screen.getByLabelText(zhT("header.account.passwordDialog.confirm")), { target: { value: "new-password" } });
    fireEvent.click(within(screen.getByLabelText(zhT("header.account.passwordDialog.current")).closest("form")!).getByRole("button", { name: zhT("header.account.passwordDialog.submit") }));
    expect(screen.getByRole("button", { name: "选择语言" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "关闭" })).toBeDisabled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onOpenChange).not.toHaveBeenCalled();
    finish(new Response(JSON.stringify({ detail: "incorrect password" }), { status: 401 }));
    await screen.findByText(zhT("header.account.passwordDialog.currentIncorrect"));
    expect(onPasswordChanged).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.getByRole("button", { name: "选择语言" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "选择语言" }));
    fireEvent.click(screen.getByRole("button", { name: "修改密码" }));
    expect(screen.getByLabelText(zhT("header.account.passwordDialog.current"))).toHaveValue("");
    expect(screen.getByLabelText(zhT("header.account.passwordDialog.new"))).toHaveValue("");
    fetchMock.mockRestore();
  });

  it("opens on the model settings page", () => {
    renderSettingsDialog();

    expect(screen.getByRole("button", { name: /模型配置/ })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(screen.getByText("选择模型网关渠道")).toBeInTheDocument();
    expect(screen.getByText("Agent 模型")).toBeInTheDocument();
  });

  it("saves an independent third-party Agent model", async () => {
    modelGatewayMocks.config = {
      mode: "official",
      effective: { source: "official", baseUrl: "https://relay.example/v1", apiKeyPreview: "", configured: false },
      llmEffective: { mode: "official", source: "official", baseUrl: "https://relay.example/v1", apiKeyPreview: "", configured: false, model: "brainclaw", brainclaw: true },
      agent: { mode: "inherit", baseUrl: "", apiKeyPreview: "", configured: false, model: "" },
      official: { source: "database", baseUrl: "https://relay.example/v1", apiKeyPreview: "", configured: false, environment: { baseUrl: "https://relay.example/v1", apiKeyPreview: "", configured: false } },
      custom: { llmMode: "advanced", baseUrl: "", apiKeyPreview: "", configured: false, adminBaseUrl: "", tokenName: "", tokenId: "" },
    };
    modelGatewayMocks.saveAgent.mockResolvedValue({ ok: true, data: modelGatewayMocks.config });

    renderSettingsDialog();
    fireEvent.click(screen.getByRole("tab", { name: "第三方" }));
    fireEvent.change(screen.getByPlaceholderText("https://api.example.com/v1"), {
      target: { value: "https://agent.example/v1" },
    });
    const agentApiKey = document.querySelector(
      'input[name="agent-third-party-api-key"]',
    );
    expect(agentApiKey).not.toBeNull();
    fireEvent.change(agentApiKey!, {
      target: { value: "sk-agent-secret" },
    });
    fireEvent.change(screen.getByPlaceholderText("gpt-5.2-codex"), {
      target: { value: "vendor-agent-model" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存 Agent 配置" }));

    await waitFor(() => {
      expect(modelGatewayMocks.saveAgent).toHaveBeenCalledWith({
        mode: "third_party",
        baseUrl: "https://agent.example/v1",
        apiKey: "sk-agent-secret",
        model: "vendor-agent-model",
      });
    });
  });

  it("lets BrainClaw use an editable NewAPI endpoint in custom mode", async () => {
    modelGatewayMocks.config = {
      mode: "custom",
      effective: {
        source: "custom",
        baseUrl: "http://local-newapi:3000/v1",
        apiKeyPreview: "sk-c...cret",
        configured: true,
      },
      llmEffective: {
        mode: "relayclaw_brainclaw",
        source: "official",
        baseUrl: "https://relayclaw.cdnfg.com/v1",
        apiKeyPreview: "sk-r...cret",
        configured: true,
        model: "brainclaw",
        brainclaw: true,
      },
      official: {
        source: "database",
        baseUrl: "https://relayclaw.cdnfg.com/v1",
        apiKeyPreview: "sk-r...cret",
        configured: true,
        environment: {
          baseUrl: "https://relayclaw.cdnfg.com/v1",
          apiKeyPreview: "",
          configured: false,
        },
      },
      brainclaw: {
        baseUrl: "https://relayclaw.cdnfg.com/v1",
        apiKeyPreview: "sk-r...cret",
        configured: true,
      },
      custom: {
        llmMode: "relayclaw_brainclaw",
        baseUrl: "http://local-newapi:3000/v1",
        apiKeyPreview: "sk-c...cret",
        configured: true,
        adminBaseUrl: "http://local-newapi:3000",
        tokenName: "dramaclaw",
        tokenId: "1",
      },
    };

    renderSettingsDialog();

    expect(screen.getByRole("tab", { name: "虾驿 BrainClaw（推荐）" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "高级自定义" })).toBeInTheDocument();
    expect(screen.getByText("虾脑 BrainClaw（推荐）")).toBeInTheDocument();
    const endpoint = screen.getByDisplayValue("https://relayclaw.cdnfg.com/v1");
    expect(endpoint).not.toHaveAttribute("readonly");
    expect(screen.getByText("brainclaw")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "保存并启用 BrainClaw" })).toBeEnabled();
    expect(screen.getByText("Embedding 模型")).toBeInTheDocument();
    expect(screen.getByText("媒体模型")).toBeInTheDocument();
    expect(screen.queryByText("业务模型映射")).not.toBeInTheDocument();

    modelGatewayMocks.saveBrainClaw.mockResolvedValue({ ok: true, data: modelGatewayMocks.config });
    fireEvent.change(endpoint, { target: { value: "http://127.0.0.1:8317" } });
    fireEvent.click(screen.getByRole("button", { name: "保存并启用 BrainClaw" }));
    await waitFor(() => {
      expect(modelGatewayMocks.saveBrainClaw).toHaveBeenCalledWith({
        newApiBaseUrl: "http://127.0.0.1:8317",
      });
    });

    fireEvent.click(screen.getByRole("tab", { name: "高级自定义" }));

    expect(modelGatewayMocks.setCustomLlmMode).toHaveBeenCalledWith("advanced");
    expect(screen.getByText("业务模型映射")).toBeInTheDocument();
    expect(screen.getByText("Embedding 模型")).toBeInTheDocument();
    expect(screen.getByText("媒体模型")).toBeInTheDocument();
  });

  it("keeps Recipes inside the standalone Skill dialog", () => {
    runtimeState.isCeRuntime = false;

    renderSkillsDialog();

    expect(screen.queryByRole("button", { name: /模型配置/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /媒体存储/ })).not.toBeInTheDocument();
    expect(screen.getByRole("dialog")).toHaveAccessibleName("虾画 Skills");
    expect(screen.getByText("暂无虾画 Skills")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "虾画 Recipes" })).not.toBeInTheDocument();

    openRecipesManagement();

    expect(screen.getByText("暂无虾画 Recipes")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "返回 Skills" })).toBeInTheDocument();
  });

  it("hides the Agent Key page on CE servers, which do not provide agent keys", () => {
    renderSettingsDialog({ avatarInitial: "L", displayName: "Local", passwordConfigured: true });

    expect(
      screen.queryByRole("button", { name: zhT("settings.pages.agentKeys") }),
    ).not.toBeInTheDocument();
  });

  it("falls back to model settings when a CE runtime is asked for the Agent Key page", () => {
    renderSettingsDialog(undefined, vi.fn(), "agent-keys");

    expect(
      screen.queryByRole("button", { name: zhT("settings.pages.agentKeys") }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /模型配置/ })).toHaveAttribute("aria-current", "page");
  });

  it("falls back to an available page when the requested password form is unavailable", () => {
    runtimeState.isCeRuntime = false;
    renderSettingsDialog(
      { avatarInitial: "A", displayName: "Admin", passwordConfigured: true },
      vi.fn(),
      "password",
    );

    expect(screen.getByRole("button", { name: "更换头像" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("heading", { name: "更换头像" })).toBeInTheDocument();
  });

  it("offers the Agent Key page in non-CE account settings", () => {
    runtimeState.isCeRuntime = false;
    renderSettingsDialog({ avatarInitial: "A", displayName: "Admin", passwordConfigured: true, onPasswordChanged: vi.fn() });

    const navigation = screen.getByRole("navigation", { name: "设置导航" });
    const labels = within(navigation).getAllByRole("button").map((button) => button.getAttribute("aria-label"));
    expect(labels).toEqual([
      "更换头像",
      "修改密码",
      "选择语言",
      zhT("settings.pages.agentKeys"),
    ]);
  });

  it("opens Recipes from the Skills advanced management entry", () => {
    renderSkillsDialog();


    expect(screen.getByText("暂无虾画 Skills")).toBeInTheDocument();
    expect(screen.getByText("导入 Skill (JSON)")).toBeInTheDocument();
    expect(screen.queryByText("freezone_demo")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "虾画 Recipes" })).not.toBeInTheDocument();

    openRecipesManagement();

    expect(screen.getByText("暂无虾画 Recipes")).toBeInTheDocument();
  });

  it("opens a JSON file picker from the Freezone import button", () => {
    const clickSpy = vi
      .spyOn(HTMLInputElement.prototype, "click")
      .mockImplementation(() => undefined);
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "导入 Skill (JSON)" }));

    expect(clickSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("导入 Skill")).toHaveAttribute("type", "file");
    expect(screen.getByLabelText("导入 Skill")).toHaveAttribute("accept", ".json,application/json");

    clickSpy.mockRestore();
  });

  it("opens the new Skill editor shell without saving data", () => {
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "新增" }));

    expect(screen.getByText("新增 Skill")).toBeInTheDocument();
    expect(screen.getByText("暂无虾画 Skills")).toBeInTheDocument();
    expect(screen.getByText("触发条件")).toBeInTheDocument();
    expect(screen.getByText("规则配置")).toBeInTheDocument();
    expect(screen.getByText("评估规则")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "取消" }));

    expect(screen.getByText("暂无虾画 Skills")).toBeInTheDocument();
    expect(screen.queryByText("新增 Skill")).not.toBeInTheDocument();
  });

  it("opens the new Recipe editor shell from advanced management", () => {
    renderSkillsDialog();

    openRecipesManagement();
    fireEvent.click(screen.getByRole("button", { name: "新增" }));

    expect(screen.getByText("新增 Recipe")).toBeInTheDocument();
    expect(screen.getByText("暂无虾画 Recipes")).toBeInTheDocument();
    expect(screen.getByText("生成类型")).toBeInTheDocument();
    expect(screen.getAllByText("操作标识")).toHaveLength(1);
    expect(screen.getAllByText("System Prompt")).toHaveLength(1);
    expect(screen.getAllByText("必需元素")).toHaveLength(1);
    expect(screen.getByText("需要上游素材输入")).toBeInTheDocument();
    expect(screen.queryByText("跳过详细度检查")).not.toBeInTheDocument();
  });

  it("shows raw JSON that maps to the current new Recipe form fields", () => {
    renderSkillsDialog();

    openRecipesManagement();
    fireEvent.click(screen.getByRole("button", { name: "新增" }));
    fireEvent.change(screen.getByPlaceholderText("my-recipe"), {
      target: { value: "digital-product-text-plan" },
    });
    fireEvent.change(screen.getByPlaceholderText("如：电商广告图增强"), {
      target: { value: "数码智能产品详情页策划文案" },
    });

    const [operationInput, mustHaveItemsInput] =
      screen.getAllByPlaceholderText("输入后按 Enter 或逗号确认");
    fireEvent.change(operationInput, {
      target: { value: "digital-product-text-plan" },
    });
    fireEvent.keyDown(operationInput, { key: "Enter", code: "Enter" });

    fireEvent.change(screen.getByPlaceholderText("用于增强生成提示词的系统指令..."), {
      target: { value: "系统提示" },
    });

    fireEvent.change(mustHaveItemsInput, { target: { value: "【产品定位】" } });
    fireEvent.keyDown(mustHaveItemsInput, { key: "Enter", code: "Enter" });

    fireEvent.change(screen.getByPlaceholderText("给规划器的简短提示（~30字）"), {
      target: { value: "规划提示" },
    });
    fireEvent.change(screen.getByPlaceholderText("产出特征描述（~50字）"), {
      target: { value: "输出描述" },
    });
    fireEvent.click(screen.getByLabelText("需要上游素材输入"));

    fireEvent.click(screen.getByRole("button", { name: "查看原始 JSON" }));

    const rawJson = JSON.parse(screen.getByLabelText("Recipe 原始 JSON").textContent ?? "{}");
    expect(rawJson).toMatchObject({
      id: "digital-product-text-plan",
      name: "数码智能产品详情页策划文案",
      output_kind: "image",
      action_keys: ["digital-product-text-plan"],
      system_prompt: "系统提示",
      must_have_items: ["【产品定位】"],
      planning_prompt: "规划提示",
      result_summary: "输出描述",
      requires_source_media: true,
    });
    expect(rawJson).not.toHaveProperty("force_enhancement");
    expect(rawJson).not.toHaveProperty("skip_detail_check");
  });

  it("preserves legacy Recipe enhancement flags while keeping them out of the form", () => {
    freezoneAgentConfigMocks.items = [
      {
        id: "legacy-recipe",
        name: "旧版 Recipe",
        enabled: true,
        output_kind: "image",
        action_keys: ["legacy-action"],
        system_prompt: "旧版系统提示",
        planning_prompt: "旧版规划提示",
        result_summary: "旧版输出说明",
        requires_source_media: false,
        force_enhancement: true,
        skip_detail_check: true,
      },
    ];
    renderSkillsDialog();

    openRecipesManagement();
    fireEvent.click(screen.getByRole("button", { name: "编辑 旧版 Recipe" }));

    expect(screen.queryByText("跳过详细度检查")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看原始 JSON" }));
    const rawJson = JSON.parse(screen.getByLabelText("Recipe 原始 JSON").textContent ?? "{}");
    expect(rawJson.force_enhancement).toBe(true);
    expect(rawJson.skip_detail_check).toBe(true);
  });

  it("copies the generated Recipe raw JSON from the raw JSON header", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    renderSkillsDialog();

    openRecipesManagement();
    fireEvent.click(screen.getByRole("button", { name: "新增" }));
    fireEvent.change(screen.getByPlaceholderText("my-recipe"), {
      target: { value: "copyable-recipe" },
    });
    fireEvent.change(screen.getByPlaceholderText("如：电商广告图增强"), {
      target: { value: "可复制 Recipe" },
    });
    fireEvent.change(screen.getByPlaceholderText("用于增强生成提示词的系统指令..."), {
      target: { value: "复制用系统提示" },
    });

    fireEvent.click(screen.getByRole("button", { name: "查看原始 JSON" }));
    const rawJsonText = screen.getByLabelText("Recipe 原始 JSON").textContent ?? "";

    fireEvent.click(screen.getByRole("button", { name: "复制 JSON" }));

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(rawJsonText));
    expect(toast.success).toHaveBeenCalledWith("Recipe JSON 已复制");
  });

  it("does not save a Freezone Recipe until all required fields are present", () => {
    renderSkillsDialog();

    openRecipesManagement();
    fireEvent.click(screen.getByRole("button", { name: "新增" }));
    fireEvent.change(screen.getByPlaceholderText("my-recipe"), {
      target: { value: "story-recipe" },
    });
    fireEvent.change(screen.getByPlaceholderText("如：电商广告图增强"), {
      target: { value: "故事 Recipe" },
    });

    expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();

    const [actionKeysInput] = screen.getAllByPlaceholderText("输入后按 Enter 或逗号确认");
    fireEvent.change(actionKeysInput, {
      target: { value: "story-action" },
    });
    fireEvent.keyDown(actionKeysInput, { key: "Enter", code: "Enter" });
    fireEvent.change(screen.getByPlaceholderText("用于增强生成提示词的系统指令..."), {
      target: { value: "系统提示" },
    });

    expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();

    fireEvent.change(screen.getByPlaceholderText("给规划器的简短提示（~30字）"), {
      target: { value: "规划提示" },
    });
    fireEvent.change(screen.getByPlaceholderText("产出特征描述（~50字）"), {
      target: { value: "输出概述" },
    });

    expect(screen.getByRole("button", { name: "保存" })).not.toBeDisabled();
  });

  it("adds and removes rating band rows in the new Skill editor", () => {
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "新增" }));

    expect(screen.queryByPlaceholderText("该分数段的描述")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "添加锚点" }));

    const scoreInput = screen.getByPlaceholderText("0");
    expect(scoreInput).toBeInTheDocument();
    expect(scoreInput).toHaveAttribute("min", "0");
    expect(scoreInput).toHaveAttribute("max", "10");
    expect(scoreInput).toHaveAttribute("step", "0.5");
    expect(screen.getByPlaceholderText("该分数段的描述")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "删除评分锚点" }));

    expect(screen.queryByPlaceholderText("该分数段的描述")).not.toBeInTheDocument();
  });

  it("adds and removes visual and text dimension rows in the new Skill editor", () => {
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "新增" }));

    expect(screen.queryByPlaceholderText("维度名称")).not.toBeInTheDocument();

    const addDimensionButtons = screen.getAllByRole("button", { name: "添加维度" });
    fireEvent.click(addDimensionButtons[0]);
    fireEvent.click(addDimensionButtons[1]);

    expect(screen.getAllByPlaceholderText("维度名称")).toHaveLength(2);
    const weightInputs = screen.getAllByPlaceholderText("1");
    expect(weightInputs).toHaveLength(2);
    for (const weightInput of weightInputs) {
      expect(weightInput).toHaveAttribute("min", "0");
      expect(weightInput).toHaveAttribute("max", "1");
      expect(weightInput).toHaveAttribute("step", "0.1");
    }
    expect(screen.getAllByPlaceholderText("维度描述")).toHaveLength(2);

    fireEvent.click(screen.getAllByRole("button", { name: "删除评估维度" })[0]);

    expect(screen.getAllByPlaceholderText("维度名称")).toHaveLength(1);
  });

  it("shows raw JSON that maps to the current new Skill form fields", () => {
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "新增" }));
    fireEvent.change(screen.getByPlaceholderText("my-skill"), { target: { value: "id" } });
    fireEvent.change(screen.getByPlaceholderText("general"), {
      target: { value: "category" },
    });
    fireEvent.change(screen.getByPlaceholderText("适用场景描述"), {
      target: { value: "des" },
    });
    const keywordInput = screen.getByPlaceholderText("输入关键词");
    fireEvent.change(keywordInput, {
      target: { value: "关键词" },
    });
    fireEvent.keyDown(keywordInput, {
      key: "Enter",
      code: "Enter",
    });
    fireEvent.change(keywordInput, {
      target: { value: "关键词2" },
    });
    fireEvent.keyDown(keywordInput, {
      key: "Enter",
      code: "Enter",
    });
    fireEvent.keyDown(keywordInput, {
      key: "Backspace",
      code: "Backspace",
    });
    expect(
      screen.queryByPlaceholderText(
        "textGeneration / imageGeneration / videoGeneration / audioGeneration",
      ),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("checkbox", { name: "图片生成 imageGeneration" }));
    fireEvent.change(screen.getByPlaceholderText("规划提示..."), {
      target: { value: "planhints" },
    });
    fireEvent.change(screen.getByPlaceholderText("风格指引..."), {
      target: { value: "sytleguide" },
    });
    const behaviorRulesInput = screen.getByPlaceholderText("行为规则...");
    fireEvent.change(behaviorRulesInput, {
      target: { value: "behaviorrules" },
    });
    fireEvent.keyDown(behaviorRulesInput, {
      key: "Enter",
      code: "Enter",
    });
    expect(screen.queryByText("默认画幅")).not.toBeInTheDocument();
    expect(screen.queryByText("模型偏好")).not.toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText("如：7"), { target: { value: "7" } });
    fireEvent.change(screen.getByPlaceholderText("输入规则"), {
      target: { value: "domainrules" },
    });
    fireEvent.click(screen.getByRole("button", { name: "添加锚点" }));

    expect(screen.getByRole("button", { name: "删除 关键词" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "删除 关键词2" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "删除 imageGeneration" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "编辑 关键词" }));
    const keywordEditInput = screen.getByRole("textbox", { name: "编辑 关键词" });
    expect(keywordEditInput).toHaveValue("关键词");
    expect(screen.queryByRole("button", { name: "编辑 关键词" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "删除 关键词" })).toBeInTheDocument();
    fireEvent.change(keywordEditInput, {
      target: { value: "关键词编辑" },
    });
    fireEvent.keyDown(keywordEditInput, {
      key: "Enter",
      code: "Enter",
    });
    expect(screen.getByRole("button", { name: "删除 关键词编辑" })).toBeInTheDocument();

    const addDimensionButtons = screen.getAllByRole("button", { name: "添加维度" });
    fireEvent.click(addDimensionButtons[0]);
    fireEvent.click(addDimensionButtons[1]);

    fireEvent.change(screen.getByPlaceholderText("0"), { target: { value: "10" } });
    fireEvent.change(screen.getByPlaceholderText("该分数段的描述"), {
      target: { value: "分数段描述" },
    });

    const weightInputs = screen.getAllByPlaceholderText("1");
    fireEvent.change(weightInputs[0], { target: { value: "0.1" } });
    fireEvent.change(weightInputs[1], { target: { value: "0.9" } });

    fireEvent.click(screen.getByRole("button", { name: "查看原始 JSON" }));

    expect(screen.getByRole("button", { name: "收起原始 JSON" })).toBeInTheDocument();
    const rawJson = JSON.parse(screen.getByLabelText("原始 JSON").textContent ?? "{}");

    expect(rawJson).toMatchObject({
      id: "id",
      description: "des",
      category: "category",
      triggers: {
        keywords: ["关键词编辑"],
        node_scopes: ["imageGeneration"],
      },
      planning: {
        planning_notes: "planhints",
        prompt_guide: "sytleguide",
        conduct_rules: ["behaviorrules"],
      },
      evaluation: {
        rating_bands: [
          {
            score: 10,
            description: "分数段描述",
          },
        ],
        visual_review_items: [
          {
            name: "",
            weight: 0.1,
            description: "",
          },
        ],
        text_review_items: [
          {
            name: "",
            weight: 0.9,
            description: "",
          },
        ],
        quality_threshold: 7,
        domain_constraints: ["domainrules"],
      },
    });
    expect(rawJson.planning.default_aspect_ratios).toBeUndefined();
    expect(rawJson.planning.model_preferences).toBeUndefined();
  });

  it("copies the generated Skill raw JSON from the raw JSON header", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "新增" }));
    fireEvent.change(screen.getByPlaceholderText("my-skill"), {
      target: { value: "copyable-skill" },
    });
    fireEvent.change(screen.getByPlaceholderText("general"), {
      target: { value: "poster" },
    });
    fireEvent.change(screen.getByPlaceholderText("适用场景描述"), {
      target: { value: "可复制 Skill" },
    });
    const keywordInput = screen.getByPlaceholderText("输入关键词");
    fireEvent.change(keywordInput, {
      target: { value: "海报" },
    });
    fireEvent.keyDown(keywordInput, {
      key: "Enter",
      code: "Enter",
    });

    fireEvent.click(screen.getByRole("button", { name: "查看原始 JSON" }));
    const rawJsonText = screen.getByLabelText("原始 JSON").textContent ?? "";

    fireEvent.click(screen.getByRole("button", { name: "复制 JSON" }));

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(rawJsonText));
    expect(toast.success).toHaveBeenCalledWith("Skill JSON 已复制");
  });

  it("saves a new Freezone Skill through account config storage", async () => {
    freezoneAgentConfigMocks.save.mockResolvedValue({
      id: "story-skill",
      description: "故事规则",
      category: "general",
    });
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "新增" }));
    fireEvent.change(screen.getByPlaceholderText("my-skill"), {
      target: { value: "story-skill" },
    });
    fireEvent.change(screen.getByPlaceholderText("适用场景描述"), {
      target: { value: "故事规则" },
    });
    fireEvent.change(screen.getByPlaceholderText("输入关键词"), {
      target: { value: "故事" },
    });
    fireEvent.keyDown(screen.getByPlaceholderText("输入关键词"), { key: "Enter" });
    fireEvent.click(screen.getByRole("button", { name: "添加 Recipe" }));
    fireEvent.change(screen.getByPlaceholderText("输入 Recipe ID"), {
      target: { value: "story-recipe" },
    });
    fireEvent.keyDown(screen.getByPlaceholderText("输入 Recipe ID"), { key: "Enter" });
    fireEvent.change(screen.getByPlaceholderText("规划提示..."), {
      target: { value: "根据故事需求动态规划。" },
    });
    fireEvent.change(screen.getByPlaceholderText("行为规则..."), {
      target: { value: "保持故事一致性" },
    });
    fireEvent.keyDown(screen.getByPlaceholderText("行为规则..."), { key: "Enter" });
    fireEvent.change(screen.getByPlaceholderText("如：7"), { target: { value: "7" } });
    fireEvent.change(screen.getByPlaceholderText("输入规则"), {
      target: { value: "不得偏离故事主题" },
    });
    fireEvent.click(screen.getByRole("button", { name: "添加锚点" }));
    fireEvent.change(screen.getByPlaceholderText("0"), { target: { value: "5" } });
    fireEvent.change(screen.getByPlaceholderText("该分数段的描述"), {
      target: { value: "故事完整" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    await waitFor(() => {
      expect(freezoneAgentConfigMocks.save).toHaveBeenCalledWith({
        kind: "skills",
        payload: expect.objectContaining({
          id: "story-skill",
          description: "故事规则",
          category: "general",
          allowed_recipe_ids: ["story-recipe"],
        }),
      });
    });
  });

  it("does not render Freezone Skill catalog tags in the list", async () => {
    freezoneAgentConfigMocks.items = [
      {
        id: "social-media",
        enabled: true,
        category: "social",
        description: "社交媒体内容素材制作",
        triggers: { keywords: ["instagram", "tiktok"] },
      },
    ];
    renderSkillsDialog();


    expect(screen.getByText("social-media")).toBeInTheDocument();
    expect(screen.getByText("社交媒体内容素材制作")).toBeInTheDocument();
    expect(screen.queryByText("instagram")).not.toBeInTheDocument();
    expect(screen.queryByText("tiktok")).not.toBeInTheDocument();
    expect(screen.queryByText("social")).not.toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText("搜索 Skill"), {
      target: { value: "instagram" },
    });

    expect(screen.getByText("social-media")).toBeInTheDocument();
  });

  it("renders Freezone Recipe generation type labels in the list", async () => {
    freezoneAgentConfigMocks.items = [
      {
        id: "public-welfare-poster-9-16",
        name: "公益宣传海报生成",
        enabled: true,
        output_kind: "image",
        action_keys: ["public-welfare-poster-9-16"],
        result_summary: "9:16 竖版公益宣传海报",
      },
      {
        id: "public-welfare-copy",
        name: "公益宣传文案",
        _catalog_source: "user",
        _catalog_base_source: "builtin",
        enabled: true,
        output_kind: "text",
        action_keys: ["public-welfare-copy"],
        result_summary: "温暖感人的公益宣传文案",
      },
    ];
    renderSkillsDialog();

    openRecipesManagement();

    expect(screen.getByText("公益宣传海报生成").closest("article")).toHaveTextContent("图片");
    expect(screen.getByText("公益宣传文案").closest("article")).toHaveTextContent("文本");
    expect(screen.getByText("公益宣传文案").closest("article")).toHaveTextContent("定制");
    expect(screen.queryByText("已定制")).not.toBeInTheDocument();
    expect(screen.queryByText("image")).not.toBeInTheDocument();
    expect(screen.queryByText("text")).not.toBeInTheDocument();
  });

  it("marks built-in Freezone catalog items in the list", async () => {
    freezoneAgentConfigMocks.items = [
      {
        id: "builtin-skill",
        _catalog_source: "builtin",
        enabled: true,
        category: "general",
        description: "内置规则",
        triggers: { keywords: ["builtin"] },
      },
      {
        id: "user-skill",
        enabled: true,
        category: "general",
        description: "用户规则",
        triggers: { keywords: ["user"] },
      },
    ];
    renderSkillsDialog();


    expect(screen.getByText("builtin-skill")).toBeInTheDocument();
    expect(screen.getByText("user-skill")).toBeInTheDocument();
    expect(screen.getByText("内置")).toBeInTheDocument();
    expect(screen.getByText("builtin-skill").closest("article")).toHaveTextContent("内置");
    expect(screen.getByText("user-skill").closest("article")).not.toHaveTextContent("内置");
  });

  it("marks customized built-in items and toggles pure built-ins with the full payload", async () => {
    freezoneAgentConfigMocks.items = [
      {
        id: "builtin-skill",
        schema_version: "dramaclaw.workflow-skill.v1",
        name: "内置 Skill",
        version: "1.0.0",
        _catalog_source: "builtin",
        enabled: true,
        category: "general",
        description: "内置规则",
        triggers: { keywords: ["builtin"] },
        allowed_recipe_ids: ["builtin-recipe"],
        input_parameters: [
          {
            id: "aspect_ratio",
            label: "画幅",
            type: "single_select",
            required: true,
            default: "16:9",
            options: ["16:9", "1:1"],
          },
        ],
        planning: {
          planning_notes: "根据用户目标动态规划。",
          conduct_rules: ["保持主体一致。"],
        },
        evaluation: {
          rating_bands: [{ score: 5, description: "结果清晰" }],
          quality_threshold: 4,
          domain_constraints: ["不得改变主体。"],
        },
      },
      {
        id: "customized-skill",
        _catalog_source: "user",
        _catalog_base_source: "builtin",
        enabled: true,
        category: "general",
        description: "用户定制规则",
        triggers: { keywords: ["customized"] },
      },
    ];
    freezoneAgentConfigMocks.save.mockResolvedValue({});
    renderSkillsDialog();


    expect(screen.getByText("内置 Skill").closest("article")).toHaveTextContent("内置");
    expect(screen.getByText("customized-skill").closest("article")).toHaveTextContent("定制");
    expect(screen.queryByText("已定制")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("switch", { name: "切换 内置 Skill 启用状态" }));

    await waitFor(() => {
      expect(freezoneAgentConfigMocks.save).toHaveBeenCalledWith({
        kind: "skills",
        payload: {
          id: "builtin-skill",
          schema_version: "dramaclaw.workflow-skill.v1",
          name: "内置 Skill",
          version: "1.0.0",
          enabled: false,
          category: "general",
          description: "内置规则",
          triggers: { keywords: ["builtin"] },
          allowed_recipe_ids: ["builtin-recipe"],
          input_parameters: [
            {
              id: "aspect_ratio",
              label: "画幅",
              type: "single_select",
              required: true,
              default: "16:9",
              options: ["16:9", "1:1"],
            },
          ],
          planning: {
            planning_notes: "根据用户目标动态规划。",
            conduct_rules: ["保持主体一致。"],
          },
          evaluation: {
            rating_bands: [{ score: 5, description: "结果清晰" }],
            quality_threshold: 4,
            domain_constraints: ["不得改变主体。"],
          },
        },
      });
    });
  });

  it("does not save a Freezone Skill until all required fields are present", async () => {
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "新增" }));
    fireEvent.change(screen.getByPlaceholderText("my-skill"), {
      target: { value: "story-skill" },
    });
    fireEvent.change(screen.getByPlaceholderText("适用场景描述"), {
      target: { value: "故事规则" },
    });

    expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
    expect(freezoneAgentConfigMocks.save).not.toHaveBeenCalled();

    fireEvent.change(screen.getByPlaceholderText("输入关键词"), {
      target: { value: "故事" },
    });
    fireEvent.keyDown(screen.getByPlaceholderText("输入关键词"), { key: "Enter" });

    expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();
    expect(freezoneAgentConfigMocks.save).not.toHaveBeenCalled();
  });

  it("rejects imported Freezone Recipes that miss required fields", async () => {
    renderSkillsDialog();

    openRecipesManagement();
    const importInput = screen.getByLabelText("导入");
    const file = new File(
      [
        JSON.stringify({
          id: "recipe-without-system-prompt",
          name: "缺字段 Recipe",
          output_kind: "image",
          action_keys: ["missing-prompt"],
        }),
      ],
      "recipe.json",
      { type: "application/json" },
    );
    fireEvent.change(importInput, { target: { files: [file] } });

    await waitFor(() => {
      expect(freezoneAgentConfigMocks.save).not.toHaveBeenCalled();
    });
  });

  it("rejects imported Freezone Skills that miss required schema fields", async () => {
    renderSkillsDialog();

    const importInput = screen.getByLabelText("导入");
    const file = new File(
      [
        JSON.stringify({
          id: "loose-skill",
          name: "半截 Skill",
          enabled: true,
          allowed_recipe_ids: ["loose-recipe"],
          category: "video",
          description: "缺少规划和评估字段",
          triggers: { keywords: ["半截"] },
        }),
      ],
      "skill.json",
      { type: "application/json" },
    );
    fireEvent.change(importInput, { target: { files: [file] } });

    await waitFor(() => {
      expect(freezoneAgentConfigMocks.save).not.toHaveBeenCalled();
      expect(toast.error).toHaveBeenCalledWith(expect.stringContaining("planning.planning_notes"));
    });
  });

  it("exports selected Freezone config items as JSON", async () => {
    freezoneAgentConfigMocks.items = [
      {
        id: "story-skill",
        description: "故事规则",
        category: "general",
      },
      {
        id: "visual-skill",
        description: "视觉规则",
        category: "image",
      },
    ];
    const createObjectURL = vi.fn((payload: Blob | MediaSource) => {
      void payload;
      return "blob:freezone-config";
    });
    const revokeObjectURL = vi.fn();
    const anchorClick = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(() => undefined);
    const originalCreateObjectURL = URL.createObjectURL;
    const originalRevokeObjectURL = URL.revokeObjectURL;
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: createObjectURL,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      value: revokeObjectURL,
    });

    try {
      renderSkillsDialog();

        fireEvent.click(screen.getAllByRole("checkbox")[1]);
      fireEvent.click(screen.getByRole("button", { name: "导出 Skill" }));

      await waitFor(() => {
        expect(anchorClick).toHaveBeenCalledTimes(1);
      });
      expect(revokeObjectURL).toHaveBeenCalledWith("blob:freezone-config");
      const exportedBlob = createObjectURL.mock.calls[0]?.[0];
      if (!(exportedBlob instanceof Blob)) {
        throw new Error("expected Freezone export to create a Blob");
      }
      const exportedText = await exportedBlob.text();
      expect(exportedText).toContain('"id": "story-skill"');
      expect(exportedText).not.toContain('"id": "visual-skill"');
    } finally {
      Object.defineProperty(URL, "createObjectURL", {
        configurable: true,
        value: originalCreateObjectURL,
      });
      Object.defineProperty(URL, "revokeObjectURL", {
        configurable: true,
        value: originalRevokeObjectURL,
      });
      anchorClick.mockRestore();
    }
  });

  it("selects all visible items and deletes them in bulk", async () => {
    freezoneAgentConfigMocks.items = [
      {
        id: "story-skill",
        description: "故事规则",
        category: "general",
      },
      {
        id: "visual-skill",
        description: "视觉规则",
        category: "image",
      },
    ];
    freezoneAgentConfigMocks.delete.mockResolvedValue({ deleted: true });
    renderSkillsDialog();

    const [selectAll, firstItem] = screen.getAllByRole("checkbox");
    fireEvent.click(firstItem);
    expect(selectAll).toHaveAttribute("aria-checked", "mixed");
    fireEvent.click(selectAll);
    expect(selectAll).toHaveAttribute("aria-checked", "true");
    fireEvent.click(screen.getByRole("button", { name: "删除选中" }));

    await waitFor(() => {
      expect(freezoneAgentConfigMocks.delete).toHaveBeenCalledWith({
        kind: "skills",
        id: "story-skill",
      });
      expect(freezoneAgentConfigMocks.delete).toHaveBeenCalledWith({
        kind: "skills",
        id: "visual-skill",
      });
    });
  });

  it("toggles and deletes an existing Freezone Skill", async () => {
    freezoneAgentConfigMocks.items = [
      {
        id: "story-skill",
        description: "故事规则",
        category: "general",
        enabled: true,
        triggers: { keywords: ["故事"] },
      },
    ];
    freezoneAgentConfigMocks.save.mockResolvedValue({});
    freezoneAgentConfigMocks.delete.mockResolvedValue({ deleted: true });
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("switch", { name: "切换 story-skill 启用状态" }));

    await waitFor(() => {
      expect(freezoneAgentConfigMocks.save).toHaveBeenCalledWith({
        kind: "skills",
        payload: expect.objectContaining({
          id: "story-skill",
          enabled: false,
        }),
      });
    });

    fireEvent.click(screen.getByRole("button", { name: "删除 story-skill" }));
    expect(screen.getByText("删除 Skill")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "只删除 Skill" }));

    await waitFor(() => {
      expect(freezoneAgentConfigMocks.delete).toHaveBeenCalledWith({
        kind: "skills",
        id: "story-skill",
      });
    });
  });

  it("deletes a Skill with only its exclusive linked Recipes", async () => {
    freezoneAgentConfigMocks.itemsByKind = {
      skills: [
        {
          id: "story-skill",
          description: "故事规则",
          allowed_recipe_ids: ["recipe-a", "recipe-b"],
        },
        {
          id: "visual-skill",
          description: "视觉规则",
          allowed_recipe_ids: ["recipe-b"],
        },
      ],
      recipes: [
        { id: "recipe-a", output_kind: "text", result_summary: "A" },
        { id: "recipe-b", output_kind: "image", result_summary: "B" },
        { id: "recipe-c", output_kind: "video", result_summary: "C" },
      ],
    };
    freezoneAgentConfigMocks.delete.mockResolvedValue({ deleted: true });
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "删除 story-skill" }));

    expect(screen.getByText("recipe-a")).toBeInTheDocument();
    expect(screen.getByText("recipe-b")).toBeInTheDocument();
    expect(screen.queryByText("recipe-c")).not.toBeInTheDocument();
    expect(screen.getByText("可随 Skill 一起删除")).toBeInTheDocument();
    expect(screen.getByText("共享模块会保留")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "删除 Skill 和独占模块" }));

    await waitFor(() => {
      expect(freezoneAgentConfigMocks.delete).toHaveBeenCalledWith({
        kind: "skills",
        id: "story-skill",
      });
      expect(freezoneAgentConfigMocks.delete).toHaveBeenCalledWith({
        kind: "recipes",
        id: "recipe-a",
      });
      expect(freezoneAgentConfigMocks.delete).not.toHaveBeenCalledWith({
        kind: "recipes",
        id: "recipe-b",
      });
      expect(freezoneAgentConfigMocks.delete).not.toHaveBeenCalledWith({
        kind: "recipes",
        id: "recipe-c",
      });
    });
  });

  it("keeps the linked Recipe delete option hidden when all linked Recipes are shared", async () => {
    freezoneAgentConfigMocks.itemsByKind = {
      skills: [
        {
          id: "story-skill",
          description: "故事规则",
          allowed_recipe_ids: ["recipe-a"],
        },
        {
          id: "visual-skill",
          description: "视觉规则",
          allowed_recipe_ids: ["recipe-a"],
        },
      ],
      recipes: [
        { id: "recipe-a", output_kind: "text", result_summary: "A" },
      ],
    };
    freezoneAgentConfigMocks.delete.mockResolvedValue({ deleted: true });
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "删除 story-skill" }));

    expect(screen.getByText("recipe-a")).toBeInTheDocument();
    expect(screen.getByText("共享模块会保留")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "删除 Skill 和独占模块" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "只删除 Skill" }));

    await waitFor(() => {
      expect(freezoneAgentConfigMocks.delete).toHaveBeenCalledWith({
        kind: "skills",
        id: "story-skill",
      });
      expect(freezoneAgentConfigMocks.delete).not.toHaveBeenCalledWith({
        kind: "recipes",
        id: "recipe-a",
      });
    });
  });

  it.each([
    { allowed_recipe_ids: ["story-recipe"], input_parameters: [{ id: "tone", label: "Tone", type: "text", required: false }] },
    { allowedRecipeIds: ["story-recipe"], inputParameters: [{ id: "tone", label: "Tone", type: "text", required: false }] },
  ])("opens an existing Freezone Skill and forgets cleared associations (%j)", (associations) => {
    freezoneAgentConfigMocks.items = [
      {
        id: "story-skill",
        description: "故事规则",
        ...associations,
        _catalog_builtin: true,
        custom_metadata: "keep",
        category: "general",
        triggers: { keywords: ["故事"], nodeTypes: ["imageGeneration"] },
        planning: {
          default_aspect_ratios: {
            imageGeneration: "9:16",
            textGeneration: "1:1",
            videoGeneration: "auto",
          },
        },
      },
    ];
    renderSkillsDialog();

    fireEvent.click(screen.getByRole("button", { name: "编辑 story-skill" }));

    expect(screen.getByRole("dialog", { name: "编辑 Skill · story-skill" })).toBeInTheDocument();
    expect(screen.queryByText("新增 Skill")).not.toBeInTheDocument();
    expect(screen.getByDisplayValue("story-skill")).toBeInTheDocument();
    expect(screen.getByDisplayValue("故事规则")).toBeInTheDocument();
    expect(screen.getAllByText("故事").length).toBeGreaterThan(0);
    expect(screen.getByRole("checkbox", { name: "图片生成 imageGeneration" })).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "展开关联 Recipes" }));
    fireEvent.click(screen.getByRole("button", { name: "移除 story-recipe" }));
    fireEvent.click(screen.getByRole("button", { name: "删除选项" }));
    expect(screen.getByRole("button", { name: "保存" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "查看原始 JSON" }));
    const rawJson = JSON.parse(screen.getByLabelText("原始 JSON").textContent ?? "{}");
    expect(rawJson.allowed_recipe_ids).toEqual([]);
    expect(rawJson).not.toHaveProperty("input_parameters");
    expect(rawJson).not.toHaveProperty("inputParameters");
    expect(rawJson).not.toHaveProperty("allowedRecipeIds");
    expect(rawJson).not.toHaveProperty("_catalog_builtin");
    expect(rawJson.custom_metadata).toBe("keep");
    expect(rawJson.planning.default_aspect_ratios).toBeUndefined();
    expect(rawJson.planning.model_preferences).toBeUndefined();
  });

});
