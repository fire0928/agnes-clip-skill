# Codex 内置 GPT Image 首帧

以下命令从技能目录执行。`<项目>` 是已经有 `project.json` 和 `script/shots.json` 的项目目录。准备好分镜依赖的人脸、道具和场景板，再生成首帧。已有资产可直接复用。角色、道具和场景的脚本生图仍使用它们配置的通道。

```bash
python scripts/ac.py frame "<项目>" --plan "<项目>/script/frame-plan.json"
```

`--plan` 输出 JSON 任务清单，只读取镜头与参考素材。`--only S01,S02` 选择镜头，`--force` 可把已有首帧纳入计划。回忆复用镜头沿用原片段。

- `generate` · 对每个镜头实际调用一次 Codex 内置 `image_gen`。在工具的 `prompt` 中保留清单里的完整提示词，并根据 `aspect_ratio` 写明目标画幅与裁切安全边距。要求单张完整画面，避免拼贴、多格版面和水印。使用 `referenced_image_paths` 按清单顺序传入本地参考图，因为提示词用编号绑定人物和道具。清单为空时省略参考图参数。
- `source` / `plate` · 已指定原图或场景板，运行 `frame "<项目>" --only <镜头ID>` 执行本地裁切或复用。已有首帧要替换时加 `--force`。
- `tail` · 直接尾帧接力。如果前镜视频已存在，可以用同一个 `frame --only` 提取尾帧；也可以交给视频调度等待前镜。

从工具返回或保存的位置取得所选原始图片，检查身份、人数、站位、道具和场景，再导入。导入由 ffmpeg 按项目画幅缩放和居中裁切，产出实际 JPEG。重做单镜时在导入命令加 `--force`。多个镜头相继生成时，每完成一镜就导入，便于中断后重跑计划并跳过已完成的镜头。

```bash
python scripts/ac.py frame-import "<项目>" S01 "<GPT Image 生成的本地图片>"
python scripts/ac.py video "<项目>" --wait --prepared-frames
```

`--prepared-frames` 让 `prev-ref` 镜头使用已导入的构图。需要沿用上一镜动作和物件位置时，先单独完成前镜视频，用 ffmpeg 抽取其尾帧，再为本镜执行 `frame --only S02 --plan "<项目>/script/frame-plan.json" --tail-reference "<上一镜尾帧>"`。脚本把尾帧追加到参考图末尾。已有本镜首帧时，在计划与导入命令中都加 `--force`。重新提交已出片的镜头时，视频命令加 `--only S02 --force`。

内置生图无需另配 OpenAI API Key。内置工具不可用时，报告缺少的能力和仍待生成的镜头。外部生图通道在用户明确选择后使用。若所选视频通道要求首帧来自该平台的原始产物，例如 [Ark 真人首帧规则](../providers/ark_seedance.md)，在提交前与用户确认可用的视频通道或图源。
