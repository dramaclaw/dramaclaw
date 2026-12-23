<!-- lang-switch -->
**English** · [简体中文](../../zh/getting-started/configuring-models.md)

# Configuring Models

DramaClaw CE uses a NewAPI-compatible gateway for text, vision, embedding, image, video, and audio models. Model settings are stored in the local CE `settings.db`. Secrets are never returned to the browser; only masked saved-state previews are shown.

After startup, open `http://localhost:8080` and go to **Settings → Models & Channels**. The “Active” badge at the top shows the actual runtime mode, not merely the tab currently being viewed.

## Choose a gateway mode

| Mode | Use case | What you configure |
|---|---|---|
| Official | Use the models provided by RelayClaw | DC Key only |
| Custom | Route every model through your NewAPI configuration | NewAPI initialization, providers, feature models, embedding, and media models |
| Local + Official Hybrid | Use the official image and video catalog; route matching video model IDs to local ComfyUI | Official DC Key, Local NewAPI, ComfyUI URL, and workflows |

Enable the intended mode after configuring it. New jobs read the latest mode, key, and mappings. Jobs already running do not switch gateways midway.

## Agent model

The Xia Director Agent can either follow the active gateway mode or use an independent third-party endpoint. Under **Agent model**, select **Third party** and provide an OpenAI-compatible Base URL, API Key, and model name. The endpoint must support the OpenAI Responses API and tool calls. This setting affects the Agent only; image, video, audio, embedding, and other feature-model routes continue to use the selected gateway mode.

Secrets remain in the local CE settings database and are returned to the browser only as a masked preview. Changing the third-party endpoint requires entering the API Key again, which prevents a saved credential from being sent to a different host accidentally. Select **Follow current channel** to restore the existing Official, Custom, or Hybrid routing behavior.

## Official mode

Official mode is the shortest setup path:

1. Open **Official**.
2. Enter your RelayClaw DC Key.
3. Click **Save & Enable**.

DramaClaw manages the official gateway URL. RelayClaw already provides the `DC-*-LLM`, `DC-cognee-embedding`, and official media model mappings, so CE-side upstream mappings are unnecessary.

The official image/video list and its resolutions, aspect ratios, durations, and reference-media capabilities come from the bundled `src/novelvideo/official_media_models.json`.

### Preview model capabilities on the canvas

Image and video models can show up to two tags beside the name and a short introduction below it. Only models with an expanded description show a divider and that description when you hover, focus the model with the keyboard, or tap its info button on a touchscreen. The list does not add specifications; you can still adjust parameters on the node after selecting a model.

Custom catalogs can add localized display copy in the model’s `config.pickerGuide`, for example
`{"en":{"summary":"Storyboard drafting","detail":"Choose the composition before rendering at the final resolution.","tags":["Storyboards"]}}`.
Supported languages are `zh`, `en`, `pt`, and `vi`. All fields are optional; you can supply just tags. These fields do not change generation parameters or billing.

### Update the official media model catalog

Official and Local + Official Hybrid modes show the current catalog version, model count, and source:

- Click **Check for Updates** to fetch the latest catalog from DramaClaw's official publishing URL and apply it immediately.
- **Automatically update the official model catalog** is off by default. When enabled, the backend checks every five minutes by default and also checks immediately when the corresponding settings panel opens.
- Downloaded catalogs are stored locally at `state/local/official_media_models.json` and remain active after restart.
- DramaClaw rejects a remote catalog older than the active version. After an application upgrade, a newer bundled catalog takes precedence over an older local cache.
- After a successful update, an open XiaHua browser observes the catalog status every minute while automatic updates are enabled and refreshes its image and video model lists when the content SHA256 changes.
- The status API reports the active content SHA256, publishing Git revision, publication time, remote URL, and latest update error so each instance can be audited.

Official catalog updates do not change provider channels, model mappings, or capabilities maintained in Custom mode.

The official catalog defaults to the `dramaclaw-dl` bucket in Chengdu: `https://dramaclaw-dl.oss-cn-chengdu.aliyuncs.com/official-media-catalog/manifest.json`. The manifest points to a SHA256-addressed catalog snapshot that is never overwritten. The backend validates the manifest, catalog version, and content SHA256, and uses ETag revalidation. Override the default with `OFFICIAL_MEDIA_CATALOG_MANIFEST_URL`; `OFFICIAL_MEDIA_CATALOG_URL` remains as a legacy direct-JSON source. Set `OFFICIAL_MEDIA_CATALOG_POLL_SECONDS` to change the polling interval; the minimum is 60 seconds.

The repository's `publish-official-media-catalog` workflow uploads `catalogs/<sha256>.json` with a long-lived immutable cache policy, then publishes `manifest.json` with a 60-second cache policy. Configure the following as repository secrets or in the GitHub `official-media-catalog` environment:

- Variables are optional: the defaults are `oss-cn-chengdu.aliyuncs.com`, `dramaclaw-dl`, and `official-media-catalog`; override them with `OFFICIAL_CATALOG_OSS_ENDPOINT`, `OFFICIAL_CATALOG_OSS_BUCKET`, and `OFFICIAL_CATALOG_OSS_PREFIX`.
- Secrets: `OFFICIAL_CATALOG_OSS_ACCESS_KEY_ID` and `OFFICIAL_CATALOG_OSS_ACCESS_KEY_SECRET` take precedence; otherwise the workflow reuses organization-level `OSS_RELAY_AK` and `OSS_RELAY_SK`.

Keep `dramaclaw-dl` private and grant anonymous `GetObject` only for the `official-media-catalog/*` prefix. The CI identity only needs write access to that prefix. Git pull requests remain the source of truth; enabling OSS versioning is recommended for infrastructure recovery.

To obtain a DC Key, visit <https://relayclaw.cdnfg.com>.

## Custom mode

### 1. Start the local stack

Use the repository compose file (the bundled NewAPI is always part of it):

```bash
docker compose up -d
```

It starts the DramaClaw API, web frontend, and bundled NewAPI. DramaClaw normally reaches NewAPI through the container network. The browser-facing host port may differ and does not need to replace the internal URL.

The repository compose file enables the setup and channel-management features required by the settings UI. The bundled NewAPI SQLite database is stored in the Compose `newapi-data` volume. Its path is `/data/one-api.db` inside the NewAPI container, while the DramaClaw API manages it through the shared `/newapi-data/one-api.db` mount. Normally you do not enter a SQLite path or DSN manually.

### 2. Initialize Local NewAPI

Open **Custom**. When it shows “Initialization required”:

1. Set and confirm a root account password of at least eight characters for a fresh NewAPI instance.
2. Click **Initialize Local NewAPI**.

Initialization:

- Creates the first NewAPI root account only for a fresh instance.
- Creates or reuses the `dramaclaw-ce-runtime` token.
- Stores the runtime URL and token in CE local settings.
- Verifies the SQLite database and management access.

DramaClaw does not store the root password. Keep it for signing in to NewAPI. Entering a password for an already initialized instance does not reset the existing password.

### 3. Apply the recommended profile

After initialization, start with **Recommended**. One profile configures:

- Provider channels and upstream keys.
- DramaClaw feature-model mappings.
- Cognee embedding model, dimensions, and batch size.
- Image, video, and audio model mappings.

Enter each provider key separately, then click **Save & Apply All**. Keys are stored separately and never written into profile JSON. Leave an already saved key blank; entering a new value replaces it.

The recommended profile uses OpenRouter (`openai/gpt-6-luna`) for both text and vision, `qwen/qwen3-embedding-8b` for embeddings, and VolcEngine for Seedance video. For audio, it maps `seed-audio-1.0` to the same upstream ID on DoubaoAudio. Audio cloning nodes prefer this model when available. Use the picker at the bottom of the node to switch to another configured speech model without changing your voice selection. Recordings stay in your local voice library. For cloning, configure a media relay that provides a publicly reachable HTTPS URL. Only the selected recording is uploaded for the request; a relay failure stops synthesis before the model is called. CosyVoice requires a provider-issued voice ID and cannot use the recording directly in this node.

The built-in recommended profile is read-only. Switch to **My Config** to edit and persist your own JSON. The example below shows the Seed Audio mapping alongside text, vision, and embedding. It is a minimal example, not the full recommended profile; keep any other channels and mappings you still need.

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

Each `channel` references a `channels[].id`. A profile currently supports only one entry per `provider`. Switching profiles or viewing JSON only changes the pending template; it does not overwrite the active Advanced Settings. Click **Save & Apply All** to write provider channels, feature models, embedding, and media models to the backend and update the lists below. Saving Advanced Settings synchronizes them into My Config so there are not two competing configurations. After the built-in recommended profile changes, reapply it when Advanced Settings still show an older channel or model. Clearing browser data is not required.

The recommended profile does not create a ComfyUI channel by default. To use local MiniMax H3, open **Manage Channels** in Advanced Settings, add ComfyUI, then load the template from that channel's **ComfyUI Workflows** area. The template adds the workflows and creates a corresponding `MiniMax-H3-local` media-model draft.

### 4. Advanced Settings

Use Advanced Settings to adjust individual results after applying a profile.

#### Provider channels

Click **Manage Channels** to open the provider catalog supported by the current NewAPI instance. Provider types and capabilities are loaded dynamically from `/api/channel/types`, and each provider can be added once. Search by provider name or filter by text, vision, embedding, image, video, and audio capabilities. A newly added provider appears first in the configured-channel list. If the catalog fails to load, verify RelayClaw CE is running and click **Reload**.

Provider selectors for feature, embedding, and media models are filtered by their purpose. For example, video models list video-capable providers, while text features list text-capable providers. Existing selections and providers with temporarily unavailable capability metadata remain visible for inspection and correction instead of disappearing after an upgrade.

- **Save Channels** stores CE’s local channel presets.
- **Update NewAPI Channel** creates the channel on first use, then updates its key and Base URL while preserving model mappings.
- **Fetch models** retrieves upstream model names after the channel is synced and displays the count. Feature, embedding, media, and bulk model inputs offer searchable dropdown selection; save the mapping after choosing a model. Updating channel configuration clears the cached list; reopen a model dropdown or click the fetch button to refresh it.
- Manual entry remains available when the upstream has no model-list endpoint, returns an empty list, or discovery fails. The list does not identify model capabilities; choose a model suitable for the task. ComfyUI continues to use Workflow configuration.
- OpenAI channels request `GET {Base URL}/v1/models` with the saved upstream key. Do not repeat the trailing `/v1` in the Base URL. Other channels use NewAPI's provider-specific adapter.
- **Base URL Override** is normally empty. Set it only for a custom proxy or when required by the provider.

Before removing a regular provider, the confirmation shows how many feature-model, media-model, and embedding mappings are affected. Removing a saved provider immediately persists the remaining provider list. If that request fails, the local configuration is retained. Removing the final regular provider persists an empty list, so it does not return after refresh. ComfyUI keeps its dedicated cleanup confirmation described below.

After a profile is saved, a channel key should show “Saved” and a masked preview. Password dots without a “Saved” badge indicate an uncommitted browser draft.

#### Feature models

DramaClaw uses stable logical names such as `DC-character-builder-LLM`, `DC-scene-builder-LLM` and `DC-freezone-vision-LLM`. In Custom mode, keep those internal names and map them to real upstream models in NewAPI.

- Text features can use text-only models.
- Vision features send images or video and require a suitable multimodal model.
- Bulk fill changes drafts only; click Save Mapping afterward.
- Hermes may use a separate model. Other `DC-*-LLM` mappings can share one upstream model or be overridden individually.
- After an upgrade that adds a feature row (for example `DC-character-builder-LLM` in v2.0.3), the new row starts empty and is not written to NewAPI until you pick a model and click Save Mapping, or re-apply a quick profile. Until then that feature fails with `No available channel for model DC-...`.

#### Embedding

`DC-cognee-embedding` powers the novel knowledge graph and semantic retrieval. Configure:

- The upstream embedding model.
- Its output dimensions.
- Batch size, defaulting to 10.

The model and dimensions are bound when a project is created. Later changes automatically affect only new projects. Clear and rebuild the graph before changing these values for an existing project.

For embedding HTTP 400/422 errors, verify the model supports the configured dimensions and that batch size does not exceed the upstream `input` limit.

#### Image, video, and audio models

Media model configuration controls:

- Whether the model appears in XiaHua.
- Label and ordering.
- The upstream model sent to NewAPI.
- Resolution, aspect-ratio, image-quality, and duration controls.
- Text-to-video, first frame, first/last frame, image reference, all-reference, and video-edit modes.
- Reference image/video/audio limits.
- Human-review control visibility.
- Model-specific request parameters.

Custom mode lists only locally configured, enabled image and video models. An empty configuration produces an empty list; matching IDs do not inherit official descriptions or tags. Official and Hybrid modes show only the official catalog.

The **Model ID** is DramaClaw’s stable identifier. **Upstream Model** is the actual model used by the NewAPI channel; the two may differ.

##### Add an audio model in Custom mode

1. Under **Advanced Settings → Provider channels**, configure a channel that supports the intended audio operation and save its upstream key. For Seed Audio, use **DoubaoAudio** (`doubao_audio`), not the VolcEngine video channel.
2. Under **Image / Video / Audio Generation Models → Add model**, select **Audio**. Enter the model ID, select the configured channel, set the upstream model name, and turn on **Enable in XiaHua**.
3. Select **Audio purpose** using the table below. Click **Apply to config** to update the draft, then **Save Image / Video / Audio Config** below the list to write the mapping. Applying the draft alone does not activate it.

| Audio purpose | When to select it | What to check |
|---|---|---|
| **Speech synthesis** | A model reads text aloud (`audio/speech`). | A speech-only entry does not appear under **Design a voice**. For cloning, the upstream must accept a reference recording. |
| **Async audio tasks** | Score a video from a script, translate its dialogue, or separate mixed audio (e.g. `seed-audio-1.5`). | Both the gateway and channel must implement the DC-Media `audio/tasks` extension. Sample capabilities: `{"request":{"endpoint":"audio/tasks","parameters":[]},"audioTaskOperations":["video","dubbing","separation"]}`. A speech-only adapter is not sufficient. |
| **Voice design via prompted speech** | One model creates a voice preview from a description and audition text. Use this for `seed-audio-1.0`. | Uses `audio/speech` with `voiceDesignMode: "prompted_speech"`. No target model or provider-issued voice ID is required. |
| **Voice design with a target model** | The provider has a separate design model that issues a voice ID for a synthesis model. | Add the synthesis model first (e.g. `cosyvoice-v3.5-flash`, **Speech synthesis**). Then add the design model (e.g. `voice-enrollment`, `audio/voice-designs`) and select the synthesis entry as its target. Both must be enabled and the provider must support the pair. |

For an async audio model, select at least one operation supported by its channel. A dubbing-only model will not appear in the scoring or separation node. For video scoring, choose a 2–30 second MP3/WAV sample from **My voices** or connect an audio node. A provider voice ID without a sample is not sufficient. Replacing a connected reference requires confirmation and does not remove the connection.

Use **Add Node → Audio & video tools**, or the source node’s `+`. Video voice-over takes a full script and an optional voice reference; dubbing takes a target language instead. For stems, connect one WAV/MP3 (2–360 seconds). References use the media relay. Only running the node submits a model job. For the original mixed soundtrack, use the existing **Separate audio and video** tool; it does not call a model.

To verify without starting a paid job, reopen the voice design dialog. With Seed Audio configured as above, its label appears under **Design model**. With the two-model setup, select the **design** entry there; its details should show the synthesis target. In profile JSON, `config.targetModel` is the target’s **local model ID**, not its display name or necessarily its upstream name.

### 5. ComfyUI Configuration

In **Custom** mode, add ComfyUI through **Advanced Settings → Provider Channels**. In **Local + Official Hybrid**, add it through the separate **ComfyUI Configuration** section. Both modes use the same Local NewAPI and SQLite data and the same channel editor.

Click **Manage Channels** and add ComfyUI from the provider catalog to reveal the **ComfyUI Workflows** area beneath that channel. **Load MiniMax H3 Template** appears only there, so users who do not add ComfyUI never see the shortcut. Loading the template adds three starter workflows and fills `http://127.0.0.1:8188` when Base URL is empty. It does not replace a non-empty URL or an existing workflow with the same ID. Save the channel and video-model configuration afterward to persist the result to Local NewAPI.

Each ComfyUI channel configuration needs:

- One model name used by DramaClaw. It is registered in Local NewAPI and displayed in XiaHua.
- The ComfyUI service URL; the local default is `http://127.0.0.1:8188`.
- One or more workflows. Each workflow has a unique **Workflow ID** and a ComfyUI **API Format Workflow JSON** export; browser workflow JSON is not accepted.
- Media capabilities for the model, including modes, ratios, resolutions, durations, and reference-media limits.

A normal local ComfyUI instance does not require an API key, so leave it empty. Authentication is relevant only when ComfyUI is placed behind an authenticated proxy.

One model name can bind multiple workflows. DramaClaw saves the model name, Workflow IDs, and Workflow JSON to NewAPI, while RelayClaw selects the workflow for each request. XiaHua displays one unified model rather than one model per workflow.

The MiniMax H3 template uses the model name `MiniMax-H3-local` and includes text-to-video, first-frame, and all-reference workflows. Its initial media capabilities enable those three modes, resolutions `480p`, `768p`, and `1080p`, and ratios `21:9`, `16:9`, `4:3`, `1:1`, `3:4`, and `9:16`. These are starter values and remain editable in media model capabilities.

Deleting one workflow removes only that route; it does not automatically delete the unified model. To remove everything, use **Clear ComfyUI configuration**, which appears only after ComfyUI is configured. After confirmation, it removes the ComfyUI channel, workflows, and related media model mappings from local settings and NewAPI. Existing projects and generated media are preserved.

## Local + Official Hybrid mode

Hybrid mode keeps RelayClaw while generating selected video models through Local ComfyUI:

1. Save the DC Key under **Official**.
2. Initialize NewAPI once under **Custom**; the same SQLite database is reused.
3. Open **Local + Official Hybrid**.
4. Open the separate **ComfyUI Configuration** section, click **Manage Channels**, and add ComfyUI from the catalog.
5. Load the MiniMax H3 template from that channel's **ComfyUI Workflows** area. Alternatively, enter a local video model name and add one or more Workflow IDs with **API Format Workflow JSON**. The local default URL is `http://127.0.0.1:8188`.
6. Save video configuration and enable Hybrid mode.

The ComfyUI API key is optional. Workflows must use API Format, not the browser workflow format. Custom and Hybrid modes share the ComfyUI channel, workflows, and media capabilities; saving them in either mode updates the same configuration.

While the ComfyUI channel exists, the MiniMax H3 template button remains in that channel's **ComfyUI Workflows** area so missing templates can be restored. Loading it again merges the templates into existing workflows and preserves user-configured workflows with the same Workflow IDs. If the ComfyUI URL is empty, the UI fills `http://127.0.0.1:8188`; it does not replace a non-empty custom URL.

Hybrid routing uses the model ID without changing the official image or video list, descriptions, or tags. A matching official video model can run via local ComfyUI. To select a local-only model on the canvas, use Custom mode. Saving video configuration persists the ComfyUI channel first and then its media models. DramaClaw does not automatically fall back to the official model after a local failure. The user chooses whether to retry or switch models. Hybrid mode manages Local ComfyUI video models only, so it does not require OpenRouter, VolcEngine, or other official upstream provider settings.

## Reference media storage

Image editing, video first/last frames, reference images, and identity images require upstream services to read local files. Go to **Settings → Media Storage** and configure a publicly reachable temporary media relay.

Saving first uploads a tiny test image and reads it back. A failed check leaves the previous configuration intact. Before paid image, video, or audio calls, CE also checks configured media storage. Successful checks are reused for up to 60 seconds; configuration changes require a fresh check. Local workflows without configured media storage or reference uploads remain available.

Probe objects have random names under the normal relay prefix. OSS deletion is best effort and is not a required permission. Retention rules should clean up undeleted objects and Cloudinary probes. Preflight does not guarantee continued network availability or add automatic refunds or result recovery.

### Aliyun OSS

Provide a Bucket and an AccessKey with read/write permission for that Bucket. A narrowly scoped RAM sub-account is recommended.

| UI field | Environment variable | Example or notes |
|---|---|---|
| Endpoint | `OSS_RELAY_ENDPOINT` | `oss-cn-chengdu.aliyuncs.com`, without `https://` |
| Bucket | `OSS_RELAY_BUCKET` | Temporary-media Bucket |
| AccessKey ID | `OSS_RELAY_AK` | Bucket-scoped AK |
| AccessKey Secret | `OSS_RELAY_SK` | Matching SK |
| TTL | `MEDIA_RELAY_TTL_SECONDS` | Default: 1800 seconds |

The Bucket does not need public-read access. DramaClaw generates temporary signed URLs for upstream access.

### S3-compatible storage

Select **S3 compatible** under Media Storage. This configures reference-media relay only; it does not migrate project files, backups, or OSS download acceleration.

| UI field | Environment variable | Example or notes |
|---|---|---|
| Endpoint | `S3_RELAY_ENDPOINT` | Full origin URL, e.g. `https://s3.us-east-1.amazonaws.com`; no bucket or path |
| Bucket | `S3_RELAY_BUCKET` | Existing private bucket |
| AccessKey ID / Secret | `S3_RELAY_AK` / `S3_RELAY_SK` | Explicit long-lived credentials; host AWS credentials are not used |
| Region | `S3_RELAY_REGION` | Default `us-east-1`; use the value required by your service |
| Path-style | `S3_RELAY_PATH_STYLE` | Default `0` (virtual-hosted); set `1` when required, e.g. local MinIO |
| TTL | `MEDIA_RELAY_TTL_SECONDS` | 1–604800 seconds; some media calls raise it to at least 7200 seconds |

For environment-only configuration, set `MEDIA_RELAY_PROVIDER=s3`. Saved CE database settings take precedence as a whole; environment credentials are not mixed into saved settings. S3 credentials are stored separately from OSS and Cloudinary. Leave saved credentials blank to keep them; complete keys are not returned to the browser or persisted in browser storage.

The credential needs `PutObject` and `GetObject` for `relay/*`. `DeleteObject` is optional for probe cleanup; public-read ACL and `ListBucket` are not required. Configure bucket lifecycle expiration: signed URL expiry does not delete objects. Temporary session tokens, automatic credential discovery/refresh, and separate upload/signing endpoints are not supported.

HTTPS is recommended. HTTP is supported for local MinIO testing. The returned signed URL must be reachable by the upstream model; a successful local probe does not prove external reachability. S3-compatible services vary, so validate against your target service rather than assuming every S3 extension is supported.

### Cloudinary

Enter Cloud name, API Key, API Secret, and an optional folder. Find them under **Product environment settings → API Keys** in Cloudinary. Saved database settings take precedence over environment variables, and full secrets are never returned to the frontend.

## Troubleshooting

| Symptom | What to check |
|---|---|
| No “Saved” badge after saving a key | The value may still be a browser draft. Save/update that channel or reapply the complete profile, and ensure the running image contains the latest code. |
| Adding a media model says its provider key is missing | The provider channel was not persisted to NewAPI. Save/update the channel before saving media models. |
| NewAPI reports `No available channel for model ...` | Check the logical mapping, channel status, upstream model name, and group. |
| Structured steps fail with `Exceeded maximum output retries` behind a Codex-backed relay (Codex2API etc.) | The relay drops `tool_calls` on `/v1/chat/completions`. Enable **ChatCompletions → Responses Compatibility** for that channel in the NewAPI admin. See the [troubleshooting guide](../guides/troubleshooting.md#model--gateway). |
| Local NewAPI initialization fails | Check the NewAPI service, SQLite mount, directory permissions, and `NEWAPI_PROVISIONER_ENABLED`. |
| A new model is absent from XiaHua | Verify it is enabled, has the correct media type, the complete configuration was saved, and the page was refreshed. |
| Controls do not match model capabilities | Check the media model `config`, especially resolutions, ratios, modes, and reference limits. |
| Knowledge-graph embedding fails | Check the key, upstream model, dimensions, and batch size. HTTP 429 means upstream rate limiting. |
| Reference media cannot be read | Verify media storage and that the upstream service can reach the temporary public URL. |
| Hybrid local video fails without official fallback | Expected: Hybrid mode has no automatic failure fallback. |
| ComfyUI cannot connect to `127.0.0.1:8188` | `127.0.0.1` means the environment running the DramaClaw backend. For containers or remote deployments, use a host or LAN address reachable from that backend. |
| A MiniMax H3 workflow reports missing nodes or models | Install the custom nodes and model files referenced by the recommended workflow, then adjust the workflow for local filenames and versions. |

## Related files

- `src/novelvideo/official_media_models.json`: CE official media models and capabilities.
- `.env.example`: environment variable reference.
- `docker-compose.yml` (source build) / `docker-compose.release.yml` (images): the deployment files (api + bundled NewAPI + web); the gateway mode is chosen in Settings.
- [Self-Hosting Handbook](../guides/self-hosting.md)
- [Environment Variable Reference](../reference/environment-variables.md)
