<!-- lang-switch -->
[English](../../en/getting-started/configuring-models.md) · **简体中文**

# 配置模型

DramaClaw CE 通过 NewAPI 兼容网关调用文本、视觉理解、Embedding、图片、视频和音频模型。模型设置保存在 CE 的本地 `settings.db` 中；密钥不会回传到浏览器，只会显示脱敏后的保存状态。

启动后打开 `http://localhost:8080`，进入 **设置 → 模型与渠道**。页面顶部的“当前生效”表示实际运行模式，不是当前正在查看的标签。

## 选择运行模式

| 模式 | 适用场景 | 需要配置的内容 |
|---|---|---|
| 官方 | 直接使用 RelayClaw（虾驿）提供的模型 | 只需 DC Key |
| 自定义 | 所有模型都通过自定义 NewAPI 配置 | 初始化 NewAPI、供应商渠道、业务模型、Embedding、媒体模型 |
| 本地 + 官方混合 | 图片和视频使用官方目录；同名视频模型可路由到本地 ComfyUI | 官方 DC Key、本地 NewAPI、ComfyUI URL 和 Workflow |

配置完成后点击对应模式的启用按钮。更换模式、Key 或模型后，新任务会读取新配置；正在运行的任务不会中途切换。

## Agent 模型

虾导 Agent 可以跟随当前模型渠道，也可以单独使用第三方服务。在 **Agent 模型** 中选择 **第三方**，填写兼容 OpenAI 的 Base URL、API Key 和模型名称。第三方服务必须支持 OpenAI Responses API 和工具调用。该配置只影响 Agent，图片、视频、音频、Embedding 和其他业务模型仍使用当前选择的模型渠道。

密钥只保存在 CE 本地设置数据库中，浏览器仅能看到脱敏预览。修改第三方地址时必须重新输入 API Key，避免已保存密钥被意外发送到另一个主机。选择 **跟随当前渠道** 即可恢复官方、自定义或混合模式原有的 Agent 路由。

## 官方模式

官方模式是最简单的接入方式：

1. 打开 **官方**。
2. 填写 RelayClaw DC Key。
3. 点击 **保存并启用**。

官方网关地址由 DramaClaw 固定管理。RelayClaw 已配置 `DC-*-LLM`、`DC-cognee-embedding` 和官方媒体模型，不需要在 CE 中填写上游模型映射。

官方媒体模型及其分辨率、比例、时长和参考素材能力来自 CE 内置的 `src/novelvideo/official_media_models.json`。

### 在画布上查看模型介绍

图片和视频模型的名称旁最多显示两个标签，名称下方显示已配置的简短介绍。只有填写了「展开说明」的模型，悬停、用键盘聚焦或在触屏上点信息按钮时，才会在简介下方显示分隔线和说明原文。列表不自动展示规格；选中模型后仍可在节点中调整参数。

自定义目录可在模型的 `config.pickerGuide` 中按语言填写展示文案，例如
`{"zh":{"summary":"适合先做分镜草图","detail":"先确定构图，再选择最终分辨率。","tags":["分镜"]}}`。
支持 `zh`、`en`、`pt`、`vi`。字段均为选填，也可以只填标签，不影响调用参数和费用。

### 更新官方媒体模型列表

官方模式和本地 + 官方混合模式会显示当前官方模型列表的版本、模型数量和来源：

- 点击 **立即检查更新**，可以从 DramaClaw 官方发布地址获取最新模型列表并立即应用。
- **自动更新官方模型列表**默认关闭。开启后，后端默认每 5 分钟检查一次；打开对应设置面板时也会立即检查。
- 下载的模型列表保存在本地 `state/local/official_media_models.json`，重启后继续生效。
- DramaClaw 不会安装低于当前生效版本的远端列表。应用升级后，如果新版内置列表比本地缓存更新，会优先使用新版内置列表。
- 开启自动更新后，已打开的虾画浏览器每分钟观察一次目录状态；内容 SHA256 变化时会自动刷新图片和视频模型列表。
- 状态接口会返回当前内容的 SHA256、发布 Git revision、发布时间、远端地址和最近一次更新错误，便于确认每个实例实际使用的版本。

用户在自定义模式中维护的渠道、模型映射和能力配置不受官方模型列表更新影响。

官方目录默认使用成都地域的 `dramaclaw-dl` Bucket：`https://dramaclaw-dl.oss-cn-chengdu.aliyuncs.com/official-media-catalog/manifest.json`。manifest 指向按 SHA256 命名、永不覆盖的目录快照；后端会校验 manifest、目录版本和内容 SHA256，并使用 ETag 检查更新。可通过 `OFFICIAL_MEDIA_CATALOG_MANIFEST_URL` 覆盖默认地址；`OFFICIAL_MEDIA_CATALOG_URL` 是兼容旧部署的直接 JSON 地址。轮询间隔可通过 `OFFICIAL_MEDIA_CATALOG_POLL_SECONDS` 调整，最低为 60 秒。

仓库的 `publish-official-media-catalog` 工作流负责发布：先上传带长期不可变缓存头的 `catalogs/<sha256>.json`，最后上传缓存 60 秒的 `manifest.json`。以下密钥既可配置为仓库级 Secrets，也可配置在 GitHub `official-media-catalog` environment 中：

- Variables 可选：默认使用 `oss-cn-chengdu.aliyuncs.com`、`dramaclaw-dl` 和 `official-media-catalog`；可用 `OFFICIAL_CATALOG_OSS_ENDPOINT`、`OFFICIAL_CATALOG_OSS_BUCKET`、`OFFICIAL_CATALOG_OSS_PREFIX` 覆盖。
- Secrets：优先使用 `OFFICIAL_CATALOG_OSS_ACCESS_KEY_ID`、`OFFICIAL_CATALOG_OSS_ACCESS_KEY_SECRET`；未配置时复用组织级 `OSS_RELAY_AK`、`OSS_RELAY_SK`。

`dramaclaw-dl` Bucket 本身保持私有，只对 `official-media-catalog/*` 前缀授予匿名 `GetObject`，CI 身份仅需该前缀的写权限。模型目录仍以 Git PR 为唯一内容源；建议开启 Bucket 版本控制作为基础设施灾备。

还没有 DC Key 时，可前往 <https://relayclaw.cdnfg.com> 注册或购买。

## 自定义模式

### 1. 启动本地服务

使用仓库的 compose 文件（内置 NewAPI 始终包含在内）：

```bash
docker compose up -d
```

它会启动 DramaClaw API、Web 和内置 NewAPI。默认情况下 DramaClaw 在容器网络中访问 NewAPI；浏览器访问的宿主机端口可以不同，不需要把内部地址改成浏览器地址。

仓库编排已经启用设置页所需的初始化和渠道管理能力。内置 NewAPI 的 SQLite 数据保存在 Compose 的 `newapi-data` 卷中；NewAPI 容器内路径是 `/data/one-api.db`，DramaClaw API 通过共享卷中的 `/newapi-data/one-api.db` 管理它。通常不需要手动填写 SQLite 路径或数据库 DSN。

### 2. 初始化本地 NewAPI

打开 **自定义**。如果状态为“等待初始化”：

1. 为全新的 NewAPI 设置 root 管理员密码并确认，密码至少 8 位。
2. 点击 **初始化本地 NewAPI**。

初始化会：

- 首次运行时创建 NewAPI 管理员；已经初始化时跳过该步骤。
- 创建或复用 `dramaclaw-ce-runtime` 运行令牌。
- 将运行地址和令牌保存到 CE 本地配置。
- 检查 NewAPI SQLite 数据库与管理员访问是否可用。

DramaClaw 不保存管理员密码。初始化完成后请自行保管该密码，以便登录 NewAPI 后台。对已经初始化的 NewAPI 再填写密码不会重置原密码。

### 3. 使用推荐配置

初始化完成后，推荐先使用 **推荐配置**。一份配置会同时处理：

- 供应商渠道及上游 Key。
- DramaClaw 业务模型映射。
- Cognee Embedding 模型、维度和批量大小。
- 图片、视频和音频模型映射。

按渠道填写 API Key，然后点击 **保存并应用全部配置**。Key 独立保存，不会写入配置 JSON；已经保存的 Key 可以留空，重新输入会替换旧值。

推荐模板的文本和视觉模型都通过 OpenRouter 调用 `openai/gpt-6-luna`，Embedding 使用 `qwen/qwen3-embedding-8b`，Seedance 视频使用 VolcEngine 渠道。音频方面，DoubaoAudio 渠道使用同名的 `seed-audio-1.0` 映射。虾画的音频克隆节点会优先选择这个模型；也可以在节点底部切换到项目中已配置的其他语音模型。切换模型不会更换已选的参考音色。参考录音仍保存在本地；克隆配音时会先上传到媒体中转，再将可从公网访问的 HTTPS 链接发给网关。请先配置媒体中转；中转失败不会调用模型。需要供应商音色 ID 的 CosyVoice 不能直接使用该节点的参考录音。

内置推荐配置是只读模板。切换到 **我的配置** 后可以编辑 JSON，保存后的个人配置会在下次打开时恢复。下面用一份最小示例展示 Seed Audio 如何与文本、视觉和 Embedding 一起配置。它不是完整推荐模板；编辑已有配置时，请保留仍在使用的其他渠道和映射。

```json
{
  "version": 2,
  "name": "My CE profile",
  "channels": [
    {
      "id": "openrouter",
      "provider": "openrouter",
      "baseUrl": "",
      "priority": 0,
      "settings": {}
    },
    {
      "id": "doubao_audio",
      "provider": "doubao_audio",
      "type": 62,
      "baseUrl": "",
      "priority": 0,
      "settings": {}
    }
  ],
  "featureModels": {
    "text": {"channel": "openrouter", "model": "openai/gpt-6-luna"},
    "vision": {"channel": "openrouter", "model": "openai/gpt-6-luna"},
    "overrides": {}
  },
  "embedding": {
    "channel": "openrouter",
    "model": "qwen/qwen3-embedding-8b",
    "dimension": 1024,
    "batchSize": 10
  },
  "mediaModels": {
    "seed-audio-1.0": {
      "channel": "doubao_audio",
      "model": "seed-audio-1.0",
      "mediaType": "audio",
      "label": "Seed Audio",
      "enabled": true,
      "sortOrder": 100,
      "config": {
        "request": {"endpoint": "audio/speech", "parameters": []},
        "voiceDesignMode": "prompted_speech"
      }
    }
  }
}
```

`channel` 引用 `channels[].id`。当前一个 profile 中同一 `provider` 只能配置一次。切换配置或查看 JSON 只会切换待应用模板，不会覆盖当前已经生效的高级配置；点击 **保存并应用全部配置** 后，供应商渠道、业务模型、Embedding 和媒体模型才会一起写入后端并更新下方列表。高级配置保存后会同步为当前个人配置，避免两套配置同时生效。推荐配置升级后，如果下方仍显示旧渠道或旧模型，重新应用推荐配置即可，不需要清理浏览器数据。

推荐配置不默认创建 ComfyUI 渠道；需要使用本地 MiniMax H3 时，请在高级配置中先通过 **渠道管理** 添加 ComfyUI，再在该渠道的 **ComfyUI Workflows** 区域载入模板。模板会补入 Workflow，并生成对应的 `MiniMax-H3-local` 媒体模型草稿。

### 4. 高级配置

高级配置用于逐项调整推荐配置应用后的结果。

#### 供应商渠道

点击 **渠道管理** 打开当前 NewAPI 支持的供应商目录。渠道类型及能力从 `/api/channel/types` 动态读取，每个供应商只能添加一次。目录支持按名称搜索，以及按文本、视觉理解、Embedding、图片、视频和音频等能力筛选；刚添加的渠道会显示在已配置渠道列表顶部。渠道目录加载失败时，先确认 RelayClaw CE 正常运行，再点击 **重新加载**。

业务模型、Embedding 和媒体模型的渠道选择框会按照用途筛选：例如视频模型只列出支持视频能力的渠道，文本模型只列出支持文本能力的渠道。已有配置或暂时缺少能力元数据的渠道仍会保留，便于检查和修正，不会在升级后直接消失。

- **保存渠道配置**：保存 CE 本地渠道预设。
- **更新 NewAPI 渠道**：首次使用时创建渠道，后续更新 Key 和 Base URL，保留已有模型映射。
- **获取模型列表**：先同步渠道，再获取上游支持的模型；成功后按钮显示模型数量。业务模型、Embedding、媒体模型及批量填写支持搜索下拉选择，选择后仍需保存映射。更新渠道配置会清除旧列表，重新打开模型下拉框或点击获取按钮即可刷新。
- 上游没有模型列表接口、列表为空或获取失败时，仍可手动输入模型名称。列表不标注模型能力，请选择适合当前用途的模型。ComfyUI 继续通过 Workflow 配置模型。
- OpenAI 渠道的模型列表请求为 `GET {Base URL}/v1/models`，使用渠道保存的上游 Key；Base URL 不要重复带上末尾 `/v1`。其他渠道使用 NewAPI 对应的供应商适配器。
- **Base URL 覆盖**：通常留空，使用渠道默认地址；只有自建代理或供应商要求时填写。

删除普通渠道前会显示受影响的业务模型、媒体模型和 Embedding 映射数量。删除已保存渠道会立即把剩余渠道列表写回后端；如果后端保存失败，当前本地配置会保留。删除最后一个普通渠道同样会持久化为空列表，刷新后不会恢复。ComfyUI 使用独立的清理确认，详见下文。

保存推荐配置后，渠道 Key 应显示为“已保存”及脱敏预览。输入框中只有密码圆点且没有“已保存”标记时，它仍是尚未提交的草稿。

#### 业务模型

DramaClaw 使用稳定的内部逻辑模型名，例如 `DC-character-builder-LLM`、`DC-scene-builder-LLM` 和 `DC-freezone-vision-LLM`。自定义模式下，应保留这些内部名称，在 NewAPI 渠道中把它们映射到真实上游模型。

- 文本理解与生成可以选择普通文本模型。
- 视觉理解功能会发送图片或视频，必须选择支持相应输入的多模态模型。
- 批量填充只修改页面草稿，仍需点击保存映射。
- Hermes 可以使用独立模型；其他 `DC-*-LLM` 可以按需要统一映射或单独覆盖。
- 升级后如果新增了功能行（例如 v2.0.3 新增的 `DC-character-builder-LLM`），新行默认为空，不会写入 NewAPI；需要选好模型后点「保存映射」，或重新应用一次快捷配置。在此之前该功能会报 `No available channel for model DC-...`。

#### Embedding

`DC-cognee-embedding` 用于小说知识图谱和语义检索。需要设置：

- 上游 embedding 模型。
- 模型输出维度。
- 批量大小，默认 10。

Embedding 模型和维度在项目创建时绑定。修改配置只自动影响新项目；已有项目更换模型或维度前，需要清空并重建知识图谱。

出现 embedding HTTP 400/422 时，优先检查模型是否支持配置维度，以及批量大小是否超过上游单次 `input` 上限。

#### 图片、视频和音频模型

媒体模型配置同时决定：

- 虾画中是否显示该模型。
- 显示名称与排序。
- 发送给 NewAPI 的上游模型名。
- 分辨率、比例、图片质量、时长等控件选项。
- 文生视频、首帧、首尾帧、图片参考、全能参考和视频编辑等能力。
- 参考图片、视频和音频数量上限。
- 是否显示真人审核选项。
- 模型专属请求参数。

纯自定义模式只列出本地已配置且启用的图片和视频模型；没有配置时列表为空。同名模型也不会继承官方简介和标签。官方和混合模式只展示官方目录。

模型 ID 是 DramaClaw 使用的稳定名称，**上游模型名**是 NewAPI 渠道实际调用的名称，两者可以不同。

##### 在自定义模式新增音频模型

1. 在 **高级配置 → 供应商渠道** 添加支持所需音频能力的渠道，保存上游 Key。Seed Audio 使用 **DoubaoAudio**（`doubao_audio`），不是生成 Seedance 视频的 VolcEngine 渠道。
2. 在 **图片 / 视频 / 音频生成模型 → 新增模型** 中，把媒体类型选为 **音频**。填写模型 ID，选择已配置的渠道和上游模型名，勾选 **在虾画中启用**。
3. 按下表选择 **音频用途**。先点 **应用到配置** 更新草稿，再点列表下方的 **保存图片 / 视频 / 音频配置** 写入映射。只点第一步不会生效。

| 音频用途 | 什么时候选 | 如何确认 |
|---|---|---|
| **语音合成** | 模型负责把文本读出来（`audio/speech`）。 | 仅配置此用途不会出现在「按描述生成声线」中。要在节点中克隆音色，上游还必须支持参考录音。 |
| **异步音频处理（配音、翻配、分轨）** | 为视频配音、翻译原对白或从混合音频中提取声轨，例如 `seed-audio-1.5`。 | 网关和所选渠道必须实现 DC-Media 的 `audio/tasks`；只有供应商私有 API 或旧版 Speech 接口不够。能力配置示例：`{"request":{"endpoint":"audio/tasks","parameters":[]},"audioTaskOperations":["video","dubbing","separation"]}`。 |
| **按描述生成音色（提示词语音）** | 同一个模型根据音色描述和试听文本直接生成样音。配置 `seed-audio-1.0` 时选这项。 | 使用 `audio/speech`，并设置 `voiceDesignMode: "prompted_speech"`。不需要绑定目标模型，也不需要供应商音色 ID。 |
| **音色设计（绑定合成模型）** | 供应商用一个模型生成音色 ID，再交给另一个模型合成语音。 | 先添加合成模型（如 `cosyvoice-v3.5-flash`，用途选「语音合成」）；再添加设计模型（如 `voice-enrollment`，端点为 `audio/voice-designs`），并把前者选为目标。两条记录都要启用，且渠道须支持这组搭配。 |

新增「异步音频处理」模型时，至少勾选一项渠道实际支持的操作。只勾「视频翻配」的模型不会出现在配音或分轨节点中。视频配音可以从「我的音色」选一段 2–30 秒的 MP3/WAV 样音，而不必先创建音频节点；只有供应商音色 ID、没有样音的记录不能用于参考。已有画布音频连线时，需确认替换，也可以随时切回。

在画布的 **添加节点 → 音视频处理** 中选相应节点，或从素材节点右侧的 `+` 添加。**视频配音**需要完整台词，可接一段参考音色；**视频翻配**直接选择目标语言；**音轨分离**连接一个 2–360 秒的 WAV/MP3。源素材先做媒体中转；点开始处理才会提交模型任务。仅想提取视频原声时，继续用原视频工具栏的 **分离音视频**，它不调用模型。

不用发起付费任务即可检查：重新打开 **按描述生成声线**，按上述方式配置的 Seed Audio 应出现在 **生成模型** 中。若使用双模型方案，在这里选的是**设计模型**，其详情中应显示绑定的合成模型。手工编辑 JSON 时，`config.targetModel` 填目标模型的**本地模型 ID**，不是显示名称，也不一定等于上游模型名。

### 5. ComfyUI 配置

在 **自定义** 模式中，ComfyUI 通过 **高级配置 → 供应商渠道** 添加。在 **本地 + 官方混合** 模式中，通过独立的 **ComfyUI 配置** 添加。两种模式读取同一个本地 NewAPI 和 SQLite 数据，也使用相同的渠道编辑器。

点击 **渠道管理**，从渠道目录添加 ComfyUI 后，渠道下方会出现 **ComfyUI Workflows** 区域。只有这时才显示 **载入 MiniMax H3 模板**；没有添加 ComfyUI 的用户不会看到模板入口。载入模板会填入三条初始 Workflow，并在 Base URL 为空时填入 `http://127.0.0.1:8188`，但不会覆盖已有的非空地址或同 ID Workflow。载入后仍需保存渠道和视频模型配置，才会写入本地 NewAPI。

每个 ComfyUI 渠道配置需要：

- 一个 DramaClaw 使用的模型名称。该名称会注册到本地 NewAPI，并显示在虾画中。
- ComfyUI 服务地址；本机默认是 `http://127.0.0.1:8188`。
- 一条或多条 Workflow。每条包含唯一的 **Workflow ID** 和从 ComfyUI 导出的 **API Format Workflow JSON**，不能使用浏览器工作流 JSON。
- 该模型的媒体能力，例如支持模式、比例、分辨率、时长和参考素材数量。

普通本地 ComfyUI 不需要 API Key，可以留空。只有在 ComfyUI 前方部署了要求认证的代理时，才需要按代理方案提供认证信息。

同一个模型名称可以绑定多条 Workflow。DramaClaw 将模型名称、Workflow ID 和 Workflow JSON 保存到 NewAPI，具体选择哪条 Workflow 由虾驿处理；虾画只显示一个统一模型，不再为每条 Workflow 创建一个模型。

MiniMax H3 模板使用模型名 `MiniMax-H3-local`，内置文生、首帧和全能参考三条 Workflow。初始媒体能力为文生视频、首帧和全能参考，分辨率为 `480p`、`768p`、`1080p`，比例为 `21:9`、`16:9`、`4:3`、`1:1`、`3:4`、`9:16`。这些是初始值，仍可在媒体模型能力配置中调整。

删除单条 Workflow 只删除该路由，不会自动删除统一模型。需要彻底移除时，点击仅在已配置后显示的 **清除 ComfyUI 配置**，确认后会删除本地和 NewAPI 中的 ComfyUI 渠道、Workflow 及对应媒体模型映射；项目和已生成媒体不会被删除。

## 本地 + 官方混合模式

混合模式用于保留官方 RelayClaw，同时让指定视频模型从本地 ComfyUI 生成：

1. 先在 **官方** 保存 DC Key。
2. 在 **自定义** 中初始化一次 NewAPI；同一个 SQLite 不需要重复初始化。
3. 打开 **本地 + 官方混合**。
4. 打开独立的 **ComfyUI 配置**，点击 **渠道管理** 并从目录中添加 ComfyUI。
5. 在该渠道的 **ComfyUI Workflows** 区域载入 MiniMax H3 模板；也可以填写自己的本地视频模型名称，再添加一条或多条 Workflow ID 和 **API Format Workflow JSON**。本机默认地址是 `http://127.0.0.1:8188`。
6. 保存视频配置并启用混合模式。

ComfyUI API Key 是可选项。Workflow 必须是 API Format，而不是浏览器工作流格式。自定义模式与混合模式共享 ComfyUI 渠道、Workflow 和媒体模型能力配置；任一模式保存后，另一模式会读取相同结果。

ComfyUI 渠道存在时，MiniMax H3 模板按钮会保留在该渠道的 **ComfyUI Workflows** 区域，方便恢复缺少的模板。重复载入时会把模板合并到现有 Workflow 中，保留用户已经配置的同 ID Workflow；当 ComfyUI 地址为空时，会自动填入 `http://127.0.0.1:8188`，不会覆盖非空的自定义地址。

混合模式按模型 ID 路由，不改变图片和视频节点的官方列表、简介或标签。同名官方视频模型可交给本地 ComfyUI 执行；要在画布选择仅本地存在的模型，请使用纯自定义模式。保存视频配置时，DramaClaw 会先保存 ComfyUI 渠道，再保存对应媒体模型。DramaClaw 不会在本地生成失败后自动回退官方，是否重试或改选官方模型由用户决定。混合模式只管理本地视频模型，不要求再次配置 OpenRouter、火山等官方上游渠道。

## 参考媒体存储

图生图、视频首帧、首尾帧、参考图片和身份图等功能需要让上游模型读取本地文件。进入 **设置 → 媒体存储**，配置公网可访问的临时媒体 relay。

保存前会实际上传一张微小测试图片并读取校验；失败不会覆盖原有配置。CE 发起付费图片、视频或音频调用前，也会检查已配置的媒体存储，成功结果最多复用 60 秒，配置变化后重新检查。未配置媒体存储且不需要素材中转的本地流程不受影响。

测试对象使用正常中转目录下的随机路径。OSS 对象会尽力删除，没有删除权限不影响验证成功；无法删除的对象及 Cloudinary 测试对象需由存储生命周期规则清理。预检不能保证后续网络持续正常，也不会增加自动退款或结果恢复功能。

### 阿里云 OSS

需要 Bucket 和拥有该 Bucket 读写权限的 AccessKey。推荐使用只授权该 Bucket 的 RAM 子账号。

| 网页字段 | 环境变量 | 示例或说明 |
|---|---|---|
| Endpoint | `OSS_RELAY_ENDPOINT` | `oss-cn-chengdu.aliyuncs.com`，不要带 `https://` |
| Bucket | `OSS_RELAY_BUCKET` | 临时媒体 Bucket 名称 |
| AccessKey ID | `OSS_RELAY_AK` | Bucket 有限权限的 AK |
| AccessKey Secret | `OSS_RELAY_SK` | 对应 SK |
| 有效期 | `MEDIA_RELAY_TTL_SECONDS` | 默认 1800 秒 |

Bucket 无需公开读；DramaClaw 使用临时签名 URL 授权上游读取。

### S3 兼容存储

在媒体存储中选择 **S3 兼容存储**。这仅配置参考媒体中转，不迁移项目文件、备份或 OSS 下载加速。

| 网页字段 | 环境变量 | 示例或说明 |
|---|---|---|
| Endpoint | `S3_RELAY_ENDPOINT` | 完整源站 URL，例如 `https://s3.us-east-1.amazonaws.com`，不带桶名或路径 |
| Bucket | `S3_RELAY_BUCKET` | 已创建的私有桶 |
| AccessKey ID / Secret | `S3_RELAY_AK` / `S3_RELAY_SK` | 显式长期凭据，不使用宿主机 AWS 凭据 |
| Region / 地域 | `S3_RELAY_REGION` | 默认 `us-east-1`，按存储服务要求填写 |
| Path-style | `S3_RELAY_PATH_STYLE` | 默认 `0`（virtual-hosted）；服务要求时设为 `1`，例如本地 MinIO |
| 有效期 | `MEDIA_RELAY_TTL_SECONDS` | 1–604800 秒；部分媒体调用会提升到至少 7200 秒 |

仅使用环境变量时设置 `MEDIA_RELAY_PROVIDER=s3`。保存的 CE 数据库配置整体优先，不会从环境变量补混凭据。S3 凭据与 OSS、Cloudinary 分别保存；已保存密钥留空即可保留，完整密钥不会回传或持久化到浏览器存储。

凭据需要 `relay/*` 下的 `PutObject` 和 `GetObject` 权限。`DeleteObject` 仅用于尽力清理测试对象，不要求公开读 ACL 或 `ListBucket` 权限。请配置桶生命周期清理：签名 URL 过期不等于对象删除。不支持临时 session token、自动发现/刷新凭据或内外网双 endpoint。

推荐 HTTPS；本地 MinIO 测试允许 HTTP。返回的签名 URL 必须能被上游模型访问，本地预检成功不代表外部可访问。不同 S3 兼容服务存在差异，请实际验证目标服务，不承诺支持所有 S3 扩展。

### Cloudinary

填写 Cloud name、API Key、API Secret 和可选文件夹。可在 Cloudinary 控制台的 **Product environment settings → API Keys** 查看这些值。保存后本地数据库配置优先于环境变量，完整密钥不会返回前端。

## 常见问题

| 现象 | 检查方法 |
|---|---|
| 保存 Key 后高级配置仍没有“已保存”标记 | Key 可能只存在于页面草稿。重新保存对应渠道或重新应用完整配置，并确认使用的是包含最新代码的镜像。 |
| 添加媒体模型时提示缺少供应商 Key | 对应供应商渠道尚未真正写入 NewAPI；先保存/更新渠道，再保存媒体模型。 |
| NewAPI 报 `No available channel for model ...` | 检查逻辑模型映射、渠道是否启用、上游模型名及分组。 |
| 走 Codex 类中转站（Codex2API 等）时结构化环节报 `Exceeded maximum output retries` | 中转站在 `/v1/chat/completions` 上丢掉了 `tool_calls`。到 NewAPI 后台给该渠道开启 **ChatCompletions → Responses Compatibility**。详见[排错指南](../guides/troubleshooting.md#模型--网关类)。 |
| 本地 NewAPI 初始化失败 | 检查 NewAPI 服务、SQLite 挂载、目录权限和 `NEWAPI_PROVISIONER_ENABLED`。 |
| 虾画没有显示新增模型 | 确认模型已启用、媒体类型正确、已保存全部配置并刷新页面。 |
| 模型控件与实际能力不一致 | 检查媒体模型的 `config`，尤其是分辨率、比例、模式和参考素材上限。 |
| 知识图谱 embedding 失败 | 检查 embedding Key、上游模型、维度和批量大小；429 表示上游限流。 |
| 参考图或首帧无法读取 | 检查媒体存储配置和临时 URL 是否能被上游公网访问。 |
| 混合模式本地视频失败后没有走官方 | 这是预期行为；混合模式不做自动失败回退。 |
| ComfyUI 无法连接 `127.0.0.1:8188` | `127.0.0.1` 指 DramaClaw 后端所在环境。容器或远程部署时改为后端可访问的宿主机名或局域网地址。 |
| MiniMax H3 Workflow 执行时报节点或模型缺失 | 确认 ComfyUI 已安装推荐 Workflow 使用的自定义节点和模型文件，并按本机安装情况修改 Workflow。 |

## 相关文件

- `src/novelvideo/official_media_models.json`：CE 官方媒体模型与能力。
- `.env.example`：环境变量参考。
- `docker-compose.yml`（源码构建）/ `docker-compose.release.yml`（镜像）：部署文件（api + 内置 NewAPI + web），网关模式在设置页选择。
- [自托管手册](../guides/self-hosting.md)
- [环境变量参考](../reference/environment-variables.md)
