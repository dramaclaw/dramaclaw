# 图片节点的 SVG 与 GIF 输出

图片工具栏的「矢量图」「动态图」支持 NewAPI 的 `LingShan-G26-Fast` 和 `LingShan-G26-Pro`。工具栏只列出当前用户可用且支持所选格式的模型，优先选中 Fast。每次确认只发起一个 `freezone_gen` 图片任务。结果节点支持预览、下载、删除和重新生成，刷新后可继续等待。

| 功能 | 项目接口（POST） | DC-Media 图片编辑参数 |
| --- | --- | --- |
| 矢量图 | `/api/v1/projects/{project}/freezone/image/vectorize` | `output_format=svg` |
| 动态图 | `/api/v1/projects/{project}/freezone/image/animate` | `output_format=gif`，实测默认 9 帧，每帧 200 毫秒 |

两个接口均接收 `image_url`、`canvas_id`、`node_id`、`model` 和 `catalog_id`。报价与提交使用同一条模型目录记录。工具栏优先选中 Fast，提交时必须明确传入 `model`。缺少模型名、模型名为空白或仅传 `catalog_id` 时，服务端返回 HTTP 409，提示刷新页面并重新确认模型和报价，不创建任务。指定的模型不可用时返回错误。服务端校验项目编辑权限、项目内源文件和当前用户的图片模型目录，通过现有图片生成任务调用 `/v1/images/edits`。按 [DC-Media 第 6 节](https://github.com/dramaclaw/dramaclaw-gateway/blob/main/dc-media-protocol.md) 发送 `image: [URL]` 和顶层 `output_format`，供应商私有参数只在虾驿内部处理。按原图显示方向选择最接近的可用比例。GIF 参考图按单帧长边等比缩小，保留项目原图，小图不放大。GIF 的每帧和整张帧图都要满足像素限制，方图使用 832×832，9∶16 使用 624×1104。尺寸表在 `freezone/image_outputs.py`。

只保存通过格式检查的静态 SVG（最大 12 MiB）和多帧 GIF（最大 30 MiB）。文件保存至项目的 `freezone/_outputs/freezone_gen/`。生成失败时显示错误，由用户确认后重新生成。已生成视频的旧节点仍可调用 `/image/animate-gif` 免费重试转码。

## 上线与验证

1. 先部署支持原生 SVG 的虾驿 Qianfan 适配器。适配器收到 `output_format=svg` 后为 GPT Image 2.6 补充 SVG 编写模型。使用链接作为参考图时，向上游发送 JSON 的 `svg.model`。使用文件或内联图片时，向上游发送表单字段 `svg[model]`。确认上游账号有权使用网关配置的编写模型。
2. 按需在媒体模型目录分别开放 `LingShan-G26-Fast` 和 `LingShan-G26-Pro`。自定义 NewAPI 和 EE 各自使用已配置的目录。参照 `src/novelvideo/official_media_models.json` 在 `request.parameters` 中声明 `output_format`，为 `image_to_image` 模式选择已开放的 `gif`、`svg`，不设置默认格式。EE 需逐一核对 `freezone.image_generate` 中各模型的 1K、low 单张报价及实际结算，特别是 SVG 编写模型的额外成本。
3. 在画布选中一张图片，分别点击两个入口，切换 Fast 和 Pro，确认报价后生成。检查只发起一个图片任务，刷新后仍能恢复。下载 SVG 检查矢量形状，下载 GIF 检查多帧播放。若出现缺少 `svg.model` 的错误，核对实际接收请求的网关版本。
