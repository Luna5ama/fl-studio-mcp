---
name: fl-studio-mcp
description: 通过 fl-studio-mcp 服务器操作正在运行的 FL Studio：读取工程状态，编写 Piano Roll 音符和步进鼓点，加载/替换插件与 FST 预设，调整 Mixer 音量、声像和路由，编排 Pattern/Playlist，导入采样，保存 .flp，导出 WAV，整理工程。用户提到 FL Studio、FL、编曲、作曲、混音、Piano Roll、Channel Rack、Mixer、Playlist 或要在 DAW 里落地音乐想法时使用。
---

# FL Studio MCP

服务器源码与客户端：`I:\code\fl-studio-mcp`（下称 REPO）。完整工具签名见 [references/tools.md](references/tools.md)；行为细节以 REPO 的 `README.md` 和 `docs/structured-api-matrix.md` 为准。

## 新建采样器工程与独立桌面渲染

新建工程可以先取 `fl_get_sampler_project_schema`，再由 `fl_create_sampler_project` 根据 SHA-256、JSON 乐谱和本机 WAV 写出 FLP 或 ZIP。需要在一个 Piano Roll 演奏多个采样器时，可添加 `kind="layer"` 的通道并列出 `children` 索引，子通道用 `key_region` 指定包含两端的键区。可迁移的 FLP 选 `sample_paths="relative"` 并将素材放在工程目录内。见仓库 `docs/sampler-projects.md`。

要求不弹窗时，对可信的已保存 FLP 使用 `fl_render_project_background`。它在 Windows 独立桌面导出，不需要 MIDI 连接。默认检测到现有 FL 就返回错误。可以设置 `allow_existing_host=true` 让单独的后台导出进程与其共存。保留现有实例，禁止自动改用前台操作。这三个工具可以跳过实时连接及前台检查。

## 1. 接入方式

1. 当前会话若已暴露 `fl_*` 工具（如 `mcp__fl-studio__fl_connect`），直接调用。
2. 否则用仓库自带的 MCP stdio 客户端，它启动的是同一个服务器：

   ```powershell
   cd I:\code\fl-studio-mcp
   .venv\Scripts\python.exe scripts\mcp_client.py --tool fl_connection_status
   .venv\Scripts\python.exe scripts\mcp_client.py --tool fl_set_tempo --arguments '{"bpm": 128}'
   .venv\Scripts\python.exe scripts\mcp_client.py --requests <scratch>\req.json   # [{"tool":..,"arguments":{..}}, ...] 串行执行，遇失败停止
   ```

   - 输出前面有 FastMCP 横幅，结果是其后的 JSON。参数 JSON 复杂时写成 requests 文件，避免 PowerShell 引号问题。
   - 每次进程都会重新握手。同一动作序列（尤其 Piano Roll 写入、插件加载）放进一个 `--requests` 批次。
   - 慢操作（插件加载、导出）加 `--timeout 900`。
3. 同一时间只能有一个客户端控制 FL：客户端自带锁，不要并发调用，也不要和其他已连接的 MCP 客户端同时操作。

## 2. 开场检查

- 先 `fl_connect`（或 `fl_check_environment`），确认握手成功（`communication_verified`）。失败时按第 8 节排查，不要盲目重试写操作。
- 再 `fl_get_project_state`（无桌面输入）和 `fl_get_project_summary`，弄清工程名、BPM、通道/Pattern/Mixer 数量和是否有未保存修改。
- 编辑前先读目标：`fl_get_all_channels`、`fl_get_patterns`、`fl_get_all_mixer_tracks`、`fl_get_project_plugins`、`fl_get_playlist`，或一次性用 `fl_get_organization_inventory`。

## 3. 约定（最常出错的地方）

- **索引**：Channel、Mixer track、效果器 slot 从 0 开始（Mixer 0 = Master）；Pattern、Playlist track、bar 从 1 开始。插入、删除、加载插件后索引会变，重新读取再继续。
- **数值**：音量 0.0–1.0（Mixer 1.0 = 0 dB，默认 0.8）；pan -1.0（左）到 1.0（右）；插件参数通常是 0–1 归一化值；颜色是 RGB 0–255。
- **速度**：`bpm` 和 `fl_set_tempo` 用 FL 工具栏显示的 BPM；`quarter_bpm` 是 MIDI API 的四分音符读数，复合拍号下两者不同。
- **时值**：`fl_send_notes`/`fl_send_chord` 用四分音符拍（1.0 = 一拍，0.25 = 十六分）；`fl_get_target_notes`/`fl_replace_target_notes` 用原生整数 tick，PPQ 从 `fl_get_timing` 取。Pattern 长度用四分音符拍，必须是 0.25 的倍数。
- **音高**：MIDI 60 = C4（中央 C）。

## 4. 两类机制

- **结构化 API（进程内，不抢焦点）**：传输、读状态、速度/拍号、Mixer/Channel 属性、路由、Pattern 重排、Mixer 重排、改名改色、`fl_save_current_project`。
- **原生 UI 自动化（仅 Windows，英文界面与英文 OCR）**：插件加载/替换/删除/移动、FST 预设、Playlist 片段编辑、Channel Rack 行与 Playlist 轨道移动、采样导入、另存为、WAV 导出、Piano Roll 脚本触发。会把 FL 切到前台并发送鼠标键盘输入。执行前告诉用户别碰鼠标键盘，保持 Browser/Mixer/Playlist 可见，关掉无关对话框。

## 5. 安全规则

- 先读后写，写完用返回值或再次读取核对，不把“已排队”当“已完成”。
- 破坏性参数（`overwrite`、`confirm`、`replace_existing`、`allow_recreate`、`exclusive`、`fl_delete_*`、`fl_clear_piano_roll`、`mode="replace"`）只在用户明确要求时使用；需要时填 `expected_plugin`/`expected_name`/`expected_pattern` 等身份守卫，值取自刚读到的状态。
- 超时或结果不确定时，操作可能仍在 FL 里执行：先查 `fl_get_plugin_load_status`、`fl_get_plugin_preset_status`、`fl_inspect_render_state` 或重新读取工程，确认后再决定。导出不确定时绝不自动重渲染。
- 文件路径一律绝对路径。保存已命名工程用 `fl_save_current_project(expected_project=<当前 .flp 文件名>)`；另存为才用 `fl_save_project`。大改动前建议先保存或另存一份。
- 整理工程：`fl_get_organization_inventory` → `fl_apply_organization_plan(dry_run=True)` 预览给用户看 → 确认后 `dry_run=False`。任何失败后重新取 inventory 再规划。没用的 Mixer insert（没有通道送入、没有别的 insert 发送过来）用 `fl_delete_mixer_track(track, expected_name, confirm=True)` 从大编号往小删，Mixer 窗口要打开。

## 6. 常用流程

**写旋律/和弦（推荐，带目标守卫）**
1. `fl_get_patterns`、`fl_get_all_channels` 确认 pattern 序号和通道序号及名字；需要新 Pattern 时用 `fl_create_pattern(name, length_beats)`。
2. `fl_get_target_notes(pattern_index, channel_index, expected_pattern, expected_channel)` 拿到当前音符和 `notes_sha256`。
3. 在拿到的音符基础上编辑出完整列表（字段：`number`、`time`、`length`（tick）、`velocity`、`pan`（0–1）），调用 `fl_replace_target_notes(..., expected_notes_sha256, notes)`；它会替换该 pattern+channel 的整段乐谱，失败自动还原。
4. 需要 ComposeWithLLM 桥接已安装且首次手动运行过（Piano Roll → Tools → Scripting → ComposeWithLLM）。

**快速追加音符（作用于当前打开的 Piano Roll）**：先 `fl_select_pattern`、`fl_select_one_channel`，再 `fl_send_notes([{midi, time, duration, velocity}], mode="add")` 或 `fl_send_chord`。目标不可验证，适合草稿；精确修改用上面的流程。

**鼓点/步进**：`fl_set_step_sequence(channel, [true,false,...])`（16 步 = 一小节 4/4）或 `fl_set_grid_bit`；用 `fl_get_step_sequence` 回读。

**加载插件**：`fl_list_available_plugins(query, kind)` 取精确 catalog ID（同名 VST/VST3 要选对）→ `fl_add_plugin(plugin, "generator")` 新建乐器通道，或 `fl_add_plugin(plugin, "effect", mixer_track=N)` 放到空 slot。成功时 `status: "loaded"` 并返回实际 `channel_index` 或 `mixer_track`/`slot_index`。插件需已在 Plugin Manager 扫描过。

**调参/预设**：`fl_get_plugin_params` 找参数序号 → `fl_set_plugin_param_value(param_index, value, plugin_index, slot_index)`（通道乐器 slot_index=-1）→ `fl_get_plugin_param_value` 回读。完整状态用 `fl_save_plugin_preset`/`fl_load_plugin_preset`（.fst）。

**链接到控制器（Link to controller）**：让参数跟随自动化片段等内部控制器时，用 `fl_link_param_to_controller(plugin_index, param_index, controller, slot_index)`，`controller` 填 FL 列出的控制器名（自动化片段就是它的通道名，可从 `fl_get_all_channels` 读到）。取消链接用 `fl_unlink_param_from_controller`，查看现有链接用 `fl_list_controller_links`。全程用后台窗口消息，不动鼠标、不抢焦点，但 FL 不能最小化；每个参数大约 20 秒，按顺序逐个调用。成功时 `status` 是 `linked`/`relinked`/`unlinked`。默认 1:1 映射：链接后参数值由控制器驱动，原来的基准值不再起作用。

**混音与路由**：`fl_route_channel_to_mixer` 把通道送到 insert；`fl_set_track_volume`/`fl_set_track_pan`/`fl_set_stereo_separation`；总线用 `fl_route_to_bus`，侧链用 `fl_sidechain_mixer_track`（只建路由，不会帮你选插件内部的 sidechain 输入）；`fl_get_mixer_routing` 回读。默认保留其他 send，除非显式 `exclusive=True`。

**编排**：`fl_place_pattern_clip(pattern_index, track, start_bar)`、`fl_place_audio_clip`、`fl_move_playlist_clip`、`fl_delete_playlist_clip`。原生 OCR 只能看到可见区域内可读的片段标签：轨道名要唯一可读，关闭片段分组；完整片段列表可在保存后用 `fl_get_visible_playlist_clips(snapshot_path, expected_sha256)` 或 `fl_read_project_snapshot` 离线读取。

**导入/保存/导出**：`fl_import_sample(path, channel_type="audio_clip"|"sampler", channel_name, mixer_track)` → 放置 → 保存 → `fl_export_wav(path, render_scope="full_song"|"current_selection"|"pattern", wav_format="pcm24")`，核对返回的 `sample_rate`、`bits_per_sample`、`channels`、`frames` 和模式恢复情况。

## 7. 作曲时的做法

- 把音乐想法先写成明确的音符表（调式、和弦进行、节奏网格、力度起伏），再一次性写入，而不是一个音一个音地调用。
- 用户素材目录是 `I:\MusicProduction`（MIDI 参考、采样包、FL User Data）。导入或参考文件时用这里的绝对路径。
- 写完后可 `fl_set_loop_mode("pattern")` + `fl_play` 让用户试听，结束时 `fl_stop`。

## 8. 排障

- 未连接：确认 FL 在运行、loopMIDI 在运行、MIDI Settings 里输入端口启用了 **FL Studio MCP Controller**；然后 `fl_connect`。
- 扩展工具不可用或 UI 操作失败：`fl_check_environment` 看控制器模块、API 能力和 OCR；更新源码后需重装控制器（`scripts/install_controller.py` 或 `install.ps1`），在 FL 里把控制器类型切到 generic 再切回，并重启 MCP 服务器/客户端。
- 超时：看 FL 的 View → Script output；确认 FL 没有被模态对话框挡住。
- Piano Roll 脚本不触发：先在 FL 里手动运行一次 ComposeWithLLM；`fl_inspect_piano_bridge_state` 查看桥接状态；排队请求保留时先检查再决定，不要盲目 `fl_trigger_script`。
- 查实际 API 能力：`fl_introspect_api`。
