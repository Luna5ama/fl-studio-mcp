# FL Studio API 45 结构化能力矩阵

实机为 Windows 上的 FL Studio 26.1.7 build 5654。`fl_introspect_api` 经新启动的 stdio 服务端调用 `system.introspect`，确认了 [11 个模块的运行时表面](fl-api45-surface.json)。模块中出现某成员仅证明该成员可见。下表的 a 是直接 MIDI API，b 是 FL 进程内命令，c 是离线结构化接口，d 是有身份、前台和读回护栏的 GUI 路径。既有实机证据来自 [Windows validation](windows-validation.md)，未验证表示该替代路径仍需要真实调用和独立读回。

## API 表面与已有用法

| 需求 | API 45 表面、手册和现有代码 |
|---|---|
| Channel Rack、Mixer 与 Playlist 轨移动 | `channels.selectOneChannel`、`mixer.setActiveTrack`、`playlist.selectTrack` 能指定上下文。`mixer.setTrackNumber` 是选轨，`mixer.swapTrackChannels` 是左右声道互换。三个模块均无可见的轨顺序 setter。仓库已有 Rack/Mixer 按索引选择，新增候选为 `ui.moveJog`、`ui.jog2`、`FPT_MoveJog=8`、`FPT_Jog2=1`。命令对不同编辑器有各自语义。 [Image-Line MIDI scripting](https://www.image-line.com/fl-studio-learning-content/fl-studio-online-manual/html/midi_scripting.htm) · [FL Studio API Stubs commands](https://il-group.github.io/FL-Studio-API-Stubs/midi_controller_scripting/midi/gt%20commands/) |
| Pattern 重排、删除、插入、清空 | `patterns.movePattern(direction)` 在基线未采用。Image-Line 记录 `1` 向上、`-1` 向下，依赖 Picker 选中项。已有 `clonePattern(index, destIndex)` 和跳转/命名空槽，API 另有 `clearPattern(index)`、`duplicatePatternData`、`findFirstNextEmptyPat` 和组只读枚举。清空数据、创建空槽与删除/插入并移位应逐项验证，表面无 `deletePattern`、`insertPattern`。 [Image-Line Patterns](https://www.image-line.com/fl-studio-learning-content/fl-studio-online-manual/html/midi_scripting.htm#patterns) · [Patterns stubs](https://il-group.github.io/FL-Studio-API-Stubs/midi_controller_scripting/patterns/properties/) |
| 普通 Playlist clip | `playlist.getLiveBlockStatus` / `triggerLiveClip` 是 Performance 模式；`getVisTime*`、`scrollTo`、`selectTool` 描述视图和工具。`arrangement.selectionStart/End/Set/Clear/IsActive` 操作时间范围。表面无普通 clip 枚举或以 source/track/tick 操作 clip 的入口。`selectionClear` 是现有标尺双击的直接替代候选。 [Image-Line MIDI scripting](https://www.image-line.com/fl-studio-learning-content/fl-studio-online-manual/html/midi_scripting.htm) · [Arrangement stubs](https://il-group.github.io/FL-Studio-API-Stubs/midi_controller_scripting/arrangement/) |
| Tempo | 现有 `mixer.getCurrentTempo` 读 quarter BPM，`mixer.setCurrentTempo` 在实机接收显示 BPM。另有 `general.processRECEvent`、`mixer.getEventValue`、`mixer.getEventIDValueString`、`midi.REC_Tempo=1073741829` 和 `FPT_TempoJog=105`。Stubs 的 tempo REC 示例使用 millitempo 和 `REC_Control \| REC_UpdateControl`。事件读写及格式化读取与 UI BPM 的关系待带 6/8 的实机探针。 [REC stubs](https://il-group.github.io/FL-Studio-API-Stubs/midi_controller_scripting/midi/__rec_events/global%20properties/) |
| 保存、另存、加载、导出 | `FPT_Save=92` 和 `FPT_SaveNew=93` 在基线未使用。官方说明 SaveNew 为保存新版本。二者无路径参数。`general.getProjectTitle` 为工程元数据，本工程回报空字符串。无完整项目路径、按路径 Save As 或任意导出的直接 API。单次文件打开可走 FL 可执行文件，离线整曲渲染可核查官方 `/R` 参数。 [Image-Line MIDI scripting](https://www.image-line.com/fl-studio-learning-content/fl-studio-online-manual/html/midi_scripting.htm) · [Image-Line CLI export](https://www.image-line.com/fl-studio-learning-content/fl-studio-online-manual/html/fformats_save_export.htm) |
| 插件加载、预设与状态 | `plugins.getPresetCount/nextPreset/prevPreset` 已可用来步进程序，API 无通用任意 `.fst` 路径或添加实例接口。`mixer.getPluginMuteState/setPluginMuteState` 在运行时出现，基线效果位开关用 LED 做见证，直接 API 的索引和极性待验证。`mixer.getPluginMixLevel/setPluginMixLevel` 已用。Browser 节点导航与 `FPT_ItemMenu` 已用于已有工作流，`ui.navigateBrowserMenu/selectBrowserMenuItem` 可继续验证打开菜单后的选择语义。 [Image-Line MIDI scripting](https://www.image-line.com/fl-studio-learning-content/fl-studio-online-manual/html/midi_scripting.htm) |
| Piano Roll 脚本 | `channels.showEditor`、`ui.showWindow`、`ui.setFocused`、`FPT_F7` 可以准备编辑器上下文。可见 MIDI API 没有运行指定 `.pyscript` 的入口。`flpianoroll` 是脚本运行后操作 score 的独立 API。`FPT_Yes` 是答复键，`FPT_F7` 是编辑器切换。 [Image-Line MIDI scripting](https://www.image-line.com/fl-studio-learning-content/fl-studio-online-manual/html/midi_scripting.htm) · [Piano Roll API Stubs](https://il-group.github.io/FL-Studio-API-Stubs/piano_roll_scripting/flpianoroll/) |
| 通用导航 | 已使用 `ui.showWindow/setFocused/getFocused`、`ui.scrollWindow`、`ui.toggleBrowserNode` 和 Browser 的 `FPT_Up/Down/ItemMenu`。可单独验证 `ui.cut/copy/paste/insert/delete/enter/escape`、`ui.closeActivePopupMenu`、`FPT_Menu/ItemMenu` 和 `GT_Form/GT_Menu`。现有 Playlist 路径记录 `FPT_Menu` 打开主 File 菜单，故 Playlist caption 的 Picker 项仍由原生菜单处理。命令返回值需结合目标状态。 [Transport stubs](https://il-group.github.io/FL-Studio-API-Stubs/midi_controller_scripting/transport/) |

## 工程整理临时服务端

| 工具 | 现有步骤 → 最佳路径与证据 |
|---|---|
| `fl_organization_reorder_channels` | MIDI 盘点、选中并核对 Rack 行 → Alt+↑ → 逐次核对完整顺序。前两步保留 a/b。候选 b 为 `FPT_MoveJog` / `ui.moveJog`，需核对全局事件 ID 的排列、其他行不动和每个通道的 Mixer 目的地。 |
| `fl_organization_move_mixer` | MIDI 选中目标和预读路由 → Alt+←/→ → 独立读取轨排列、插件和通道路由。前后读 a，中间候选 b 为同一 jog 命令在 Mixer 上的语义。等价性要求完整排列、slot 身份和路由边重映射。 |
| `fl_organization_reorder_patterns` | MIDI 选中、盘点 → Ctrl+Shift+↑ → 核对只移动目标。a 候选为 `deselectAll`、`selectPattern`、`movePattern`，逐次做全序列和 clip 引用读回。 |
| `fl_organization_move_playlist` | 读 MIDI 轨名和静音 → 基于可见 header 的 Shift+滚轮 → 全序列验证和截图。候选 b 需要轨与 clip 身份一同移动，原 GUI d 已有临时服务端序列护栏。截图回执可用 a 的完整轨顺序替代。 |
| `fl_organization_sort_pattern_picker` | Playlist caption → OCR/click `Picker panel > Sort > Patterns > By name` → 排序与 multiset。优先 a 的独立 Pattern move 排出目标全排列，需包含重复名称和默认空槽测试。d 保留真正的 Picker 菜单语义，按名排序的进程内菜单入口未验证。 |
| `fl_organization_show_all_channels` | Rack filter 坐标 → OCR `All` → 截图。d 保留过滤器设置。读回可用 a 的 Rack 局部 `channelCount(False)`、`getChannelIndex` 对照全局库存。a 全局读取可脱离可见 filter；这项读取与切换 UI filter 是两个能力。 |
| `fl_organization_playlist_view` | MIDI 聚焦 → 窗口截图。若只需轨身份用 a 的 `fl_get_playlist`，若需保存时的 clip 数据用 c 的 `fl_read_project_snapshot`，画面仍使用 d。 |
| `fl_organization_rack_view` | MIDI 聚焦 → Rack 窗口截图。若只需身份和可见分组成员，可读 a 的全局和局部库存，现场画面仍用 d。 |
| `fl_organization_surface` | 组合状态、窗口列表、整窗截图。状态已有 a 的 `fl_get_project_state`；窗口标题和进程信息由后台 Win32 读取。现场像素仍用 d。 |
| `fl_organization_project_readback` | 非激活 Win32 标题校验 → MIDI 轨元数据。现路径已免前台和截图，`getProjectTitle` 当前无法替代文件名。 |

## 后台实机命令与读回

试验仅对从干净原工程复制的 `A API45 disposable probe.flp` 执行。用 `ui.showWindow` / `ui.setFocused` 准备内部编辑器，调用 `transport.globalTransport(command, value, midi.PME_System | midi.PME_FromMIDI)` 时保持另一个 Windows 进程在前台。每个操作记录调用前、返回后及独立 MIDI 读回后的前台 PID，以及完整 Channel、Mixer、Pattern 和采样范围内 Playlist 轨库存。原始记录位于 `.tmp/parallel/A/background-probes.jsonl`。以下判断依据是独立读回。多种 FPT 命令返回同一个非典型整数，与实际状态变化无明确对应。

| 上下文 | 调用与观察 | 可采用路径 |
|---|---|---|
| Channel Rack | 内部 focus ID `1`、全局选中 channel `30`。`FPT_MoveJog`、`ui.moveJog`、`FPT_Jog2`、`ui.jog2` 各试了 `+1` 和 `-1`。78 条 `(名字, REC event ID, Mixer 目的地)` 序列一致，选中 index 仍为 30。 | d 的原生 Alt+↑。结果覆盖该工程当前 Rack group 与选中行；其他 group、参数和上下文仍未验证。 |
| Mixer | 内部 focus ID `0`，`FX \| Vocal Shout` 在 133、`FX \| Big Fill` 在 134。`FPT_MoveJog(+1)` 交换 133/134，`-1` 恢复。`ui.moveJog` 同样交换并恢复。背景 PID 始终相同，`SSSAAAHHHHHH` 和 `FX \| Big Fill` 的目标轨跟随重编号，其他 76 条通道目的地保持一致。独立复测比较 173 条启用 route 的重编号、level、sidechain 和两个轨各 10 个完整 slot 记录，交换与逆操作均匹配。`FPT_Jog2` 与 `ui.jog2` 两个方向均无换轨。 | b，固定在 Mixer 上下文，用完整相邻排列、route 与 slot 身份判断成功。复测记录 `.tmp/parallel/A/mixer-routes-probe.jsonl`。 |
| Pattern | Playlist 内部 focus ID `2`。`patterns.deselectAll()`、`jumpToPattern(5)`、`selectPattern(5, 1, 0)` 后，`movePattern(+1)` 把 `Chords \| Drop Alt` 从 5 移到 6，`Chords \| Drop Stack` 从 6 移到 5，`-1` 恢复。其余 Pattern index/name/selected 库存一致。两种通用 jog 和两种 alternate jog 均未触发重排。 | a。实机按递增 index 观察到 `+1` 增加 index、`-1` 减少 index，与官方 up/down 的方向文字相反。往返保存后独立 FLP 读取确认原工程与副本的 213 个 clip、1,683 条 note 及 Pattern 映射完全一致，见 `.tmp/parallel/A/snapshot-roundtrip.json`。单程移动中间态的 clip 引用未独立验证。 |
| Playlist 轨 | `playlist.selectTrack(3)` 后，在 focus ID `2` 下给 `FPT_MoveJog`、`ui.moveJog` 各传 `+1/-1`。前 32 条轨名称序列保持一致。 | d 的轨标题 Shift+滚轮。本次读回覆盖前 32 条轨的名称。 |
| 菜单 | Mixer 内部焦点下 `FPT_Menu(1)` 和 `FPT_ItemMenu(1)` 分别使 `ui.isInPopupMenu` 从 false 变为 true，两次打开的调用前后均观测到前台属于其他进程。`FPT_Escape(1)` 两次之后仍有 popup。`ui.closeActivePopupMenu()` 两次使 popup 恢复 false。 | b 可打开通用菜单及上下文菜单和关闭 popup。菜单文字和具体子命令选择未验证。 |
| 保存现有路径 | 副本脏状态下后台 `FPT_Save(1)`，约 200 ms 后仍是 `changed=1`，后续读回 clean (`changed=0`)，保持副本标题和原 PID，副本 SHA-256 从 `0F391C38…` 变为 `A47B09B7…`。 | b 可用于已绑定副本路径的保存。应等待实际清零与文件读回。任意路径另存及 `FPT_SaveNew` 未验证。 |

## 编曲、时序与 Playlist

| 工具或内部步骤 | 现有步骤 → 最佳路径与证据 |
|---|---|
| `fl_delete_pattern` | a 绑定 Pattern 名和 index → d OCR 主 Patterns 菜单、Delete 和确认 → a 数量减一。`clearPattern` 的清空、可能弹框及 `FPT_Delete` 的 Picker 上下文均未验证。保持 d 直到目标和相邻索引、clip 引用共同读回。 |
| `fl_insert_empty_pattern_before` | a 绑定原身份 → d OCR `Insert one` → a 核对插入空位和旧 index 整体位移。`FPT_Insert` 或 a 连续移动空位未验证 Native Insert 语义。 |
| `fl_finish_empty_pattern_insert` | PID/标题、唯一空命名表单和字段校验 → 绑定 HWND 发 `WM_CLOSE` → a 安全状态。现有 Win32 步骤可后台执行。候选 b `ui.escape` / `FPT_Escape` 需要能独立绑定准确的命名表单。 |
| `fl_get_timing` / `fl_get_project_summary` / `tempo_windows` | a 读取 quarter BPM、PPQ、PPB → d 捕获已定位的 toolbar，做 OCR、几何与 Tempo hover hint，验证倍率和读数。仅 quarter BPM 和对象计数可立即走 a 的 `fl_get_project_state`。显示 BPM 的 REC 格式化读回仍未验证。历史实测 4/4 显示/quarter 140/140，6/8 为 140/70。 |
| `fl_set_tempo` / `fl_set_time_signature` | a 改 tempo／meter 并独立读回 quarter BPM／bar ticks，d 用 toolbar 读显示 BPM，tempo setter 用实测换算比。代替 OCR 要先核对 4/4、6/8 的 REC 或其他读取及还原。历史 6/8 调显示 160，API 读 quarter 80，toolbar 确认 160。 |
| `fl_get_visible_playlist_clips` | MIDI 读取 track/source identities，d 识别 HWND、截图、OCR、行头加权与标尺恢复，校准可视区并提取可读标题。c 的 FLP 读取适用于已保存的轨上内容全量读取。实时未保存且指定可见性的语义保留 d。 |
| `fl_get_playlist_clip` | d 清选和定位，局部 OCR、选中/取消像素见证、a tick 边界。c 可对完整已保存快照取记录，实时 d。历史 Pattern / Audio 实测如 384..768 与 384..496 tick。 |
| `fl_inspect_pattern_placement` | a 绑定 Pattern、轨、目标 bar 和工具后，d 确认 Picker 来源、稳定视图、目标 hint、ruler/canvas。无等价 API 的交互可点性读回，保留 d。 |
| `fl_place_pattern_clip_exact` | a 预备 → d 核对目标并单击 → 临时另存与 c 比较保存快照，检验唯一 `(pattern, track, start, length)` 差。保存快照属于读回，写入仍为 d。 |
| `fl_place_pattern_clip` | a 准备视图 → d 设 snap、Picker tab 和精确 source、校准 canvas、点击 → 选中并读取 tick 范围。已有 384..768 tick 的历史实测。 |
| `fl_place_audio_clip` | a 识别 Audio Clip channel → d 切 Audio tab、选源、校准、点位 → a 读时间范围并用像素绑定 clip。已有 384..496 tick 的历史实测。 |
| `fl_move_playlist_clip` | d 识别源与两端行高、选中像素见证及点内拖拽 → 核对新位置与原范围。`ui.cut/paste` / `FPT_Cut/Paste` 不带 clip 定位和目标轨/时间参数，组合候选未验证，保留 d。 |
| `fl_delete_playlist_clip` | d 验证目标、选中像素并原生删除 → 三次稳定缺失和像素变化。b 通用 Delete 未验证仅作用于精确选中普通 clip，选中身份仍需 d 或可信读回。 |
| `fl_clear_playlist_time_selection` / `_reset_clip_selection` | d 找标尺并双击，另用 Ctrl+D 清 clip 选择。a 候选 `arrangement.selectionClear` 对时间范围读回 `selectionStart/End/IsActive`。`playlist.deselectAll` 是否等价于 Ctrl+D 的 clip 选择语义未验证。 |
| `fl_read_project_snapshot` | c 校验 SHA-256 后解析已保存 FLP 的 clips/notes/样本路径，a 核对干净标志与所有 live channel identities，后台 Win32 核对 PID/标题。保存快照读取无需截屏，实时未保存数据及 private plugin state 超出读取覆盖。 |

## 工程文件

| 工具或内部步骤 | 现有步骤 → 最佳路径与证据 |
|---|---|
| `fl_save_project` | d Ctrl+Shift+S、唯一文件对话框、按 control ID 提交绝对路径、按路径校验覆盖；c 检测文件稳定及 FLP 文件头，a 验证 changed。b 的无路径 `FPT_Save` / `FPT_SaveNew` 只适合原路径或版本号语义。指定路径 Save As 仍走 d，既有实机保存及 FLP 完整性证据见 Windows validation。 |
| `fl_get_sampler_project_schema`、`fl_create_sampler_project` | c 从带 SHA-256 的 JSON 乐谱和本机 WAV 新建 FLP 或便携 ZIP。读取安装目录内指定版本的出厂模板，回读采样器、Layer 分键与子通道、音符、片段和自动化。详见 [Sampler 工程](sampler-projects.md)。 |
| `fl_render_project_background` | c 校验已保存 FLP，检查无运行中的 FL，在 Windows 独立桌面启动原生 CLI 导出并校验 WAV。无需前台、MIDI 或按键。 |
| `fl_export_wav` | a 检查模式/时间范围、准备 Playlist → d 触发 WAV、提交 staging、检查范围/尾音/格式控件、启动并观察渲染对话框 → c 校验 WAV、发布，最后核对恢复。整曲的 c `/R` 候选须比对渲染设置、音频内容与当前内存工程身份，选区和格式还原保留 d。历史整曲 778,050 帧、选区 75,600 帧。 |
| `fl_inspect_render_state` | 现有 Win32 PID/标题、对话框和原生控件状态检查；后台读已有 HWND，c 仅能观察文件，无法代替启动前对话框身份。 |
| `fl_cancel_unstarted_render` | PID、工程、精确 HWND 和临时目录绑定 → d 关闭单个尚未启动的窗口并检查退出。b 通用 Escape 未证明窗口与状态等价。 |
| `fl_import_sample` | a 读取身份 → d Rack caption、Add one 及 Sampler/Audio Clip、打开并选择 Load sample 及原生文件对话框 → a 验证新增通道 type/name/route。`FPT_ItemMenu` 已用于尝试打开上下文菜单，之后靠精确文本选择和路径对话框。没有可见的按路径加载样本 API；离线写 FLP 或临时源可能改变载入语义，未验证。 |

## 插件与预设

| 工具或内部步骤 | 现有步骤 → 最佳路径与证据 |
|---|---|
| `fl_add_plugin` | c 查已扫描的插件数据库 → b 导航 FL Browser、读取目标节点及打开菜单 → d OCR 精确 action，生成器激活或效果 drag/drop → a 核对实例、slot 或 route。可试 b 定向 Browser 菜单动作，任意插件路径和空效果位没有直接加载入口。既有实机 Speldosa 与 Correlometer 通过。 |
| `fl_set_plugin_enabled` 与效果 enable 读回 | Instrument 的 mute 已是 a。Effect 为 d 定位 slot 和 LED、截图读色并点击，验证稳定 LED。API 45 的 `mixer.getPluginMuteState/setPluginMuteState` 是 a 候选，先对同一非空 slot 做读、写、LED 独立验证与还原，确认状态极性。 |
| `fl_delete_plugin` | a 锁定目标和读备份信息 → d 定位 slot/wrapper、选择 Delete、识别对应种类的确认窗 → a 验证目标空置或 channel 身份位移。`FPT_ItemMenu` 仅是打开上下文菜单的候选，无法仅凭通用 Delete 确认删除语义。历史两类删除通过。 |
| `fl_save_plugin_preset` | a 准备实例 → d Wrapper / slot 菜单、`Save preset as`、提交路径 → c 核对完整 FST 和发布。`plugins.nextPreset/prevPreset` 无 FST 序列化接口，保留 d。历史有成功的 instrument / effect FST 和验证。 |
| `fl_load_plugin_preset` | c staging FST → b 尝试定位 Browser 条目或刷新 → d 检查 Browser 布局后向 wrapper/slot 拖放 → a 完成握手及已发布参数验证。b 可复用 Browser 导航，但任意 FST 到唯一目标的激活未验证。既有 Speldosa/Correlometer 有命名参数全比对。 |
| `fl_replace_plugin` | 复用 d 的加载或 native slot/wrapper activation，加 a 的 old/new identity 和目标防护。替换完整语义缺少直接 API；既有实机 Correlometer → Fruity Balance。 |
| `fl_move_effect`（同轨） | a 预读所有 slot 后逐个使用 d slot 菜单 Move up/down → a 核对相邻置换。b jog 上下文有待单独验证效果位索引及首选目标。已有同轨 `6:0 → 6:2` 读回。 |
| `fl_move_effect`（跨轨） | d/c 保存和加载 FST，a 对照目标实例和 wet，d 对照 bypass 与源删除，验证目标后才移除源。完整迁移及 automation links 无已验证 a/b 替代，历史 `7:4 → 8:3`。 |
| `fl_copy_effect` | d/c 保存和载入，a 核对来源、目标以及参数，d 做 enabled 状态独立读回。历史 `6:0 → 7:2` 源保留、wet 和 bypass 保留。 |
| `fl_link_param_to_controller` / `fl_unlink_param_from_controller` | API 45 没有创建内部控制器链接的入口（`device.linkToLastTweaked` 只链接 MIDI 硬件控制）。b 用 Browser > Current project 定位参数：Generators 节点按全局通道顺序，Effects 节点按 (轨, slot) 顺序，参数节点是名称非空的参数按索引排列；`FPT_ItemMenu` 打开参数菜单，`ui.down()` 移动菜单高亮（`ui.enter()`、`selectBrowserMenuItem`、`navigateBrowserMenu` 都不能激活该菜单项）。d 后台路径：`PrintWindow` 截图并 OCR 高亮行，`PostMessage` 发 Enter/点击，不移动指针、不切前台，但 FL 不能最小化（最小化时菜单不弹出）。Remote control settings 对话框中 Accept 是默认按钮，Internal controller 选 `(none)` 会删除链接。b 读 Current project > Remote control 列表核对结果。2026-12-07 实机：新建、重新链接、取消链接均在 FL 处于后台时通过。 |
| `windows_plugin_menu.py` | Win32 绑定 FL PID/HWND，OCR 菜单项，执行点击或 slot 拖拽并做 foreground 检查。b 仅可复用打开菜单和上下文聚焦。激活、位置及取消需要生命周期读回，背景替代未验证。 |
| `plugin_management_windows.py` 公共步骤 | a 使用目标身份和路由，d 查窗体/slot 几何、OCR/LED、滚屏、拖放、确认框和保存路径，c 做临时 FST 完整性检查。保留当前边界，依上列能力分别替换。状态、库清单、进度和取消请求自身由 MIDI、文件或服务端状态提供，执行中的插件操作仍可能走 GUI。 |

## Piano Roll 与 Windows 基础设施

| 工具或内部步骤 | 现有步骤 → 最佳路径与证据 |
|---|---|
| `fl_send_notes` | JSON 队列 + 默认 d 全局触发脚本，按请求响应；`auto_trigger=False` 仅排队。b 无已知指定脚本运行命令，保留 d。 |
| `fl_send_chord` | JSON 队列 + d 全局触发脚本，按请求响应；同上。 |
| `fl_delete_notes` | JSON 队列 + d 全局触发脚本，按请求响应；同上。 |
| `fl_clear_piano_roll` | JSON 队列 + d 全局触发脚本，按请求响应。Pattern Clear 的作用域与单 channel score 不同，保留当前桥接。 |
| `fl_trigger_script` / `fl_trigger.py` | Windows 激活 FL 后 Ctrl+Alt+Y。macOS `osascript` 激活并 Cmd+Opt+Y，可回退 `pynput`。锁覆盖触发与等待结果；候选 b 无入口，保留 d。 |
| `fl_get_target_notes` / `target_notes.py` | a 锁定 Pattern 和 channel、进程内焦点、绑定 guard → d 核对 Piano Roll caption（需时 OCR），精确选 `Tools > Scripting > ComposeWithLLM` → 请求 ID 对应脚本读回。已保存 notes 可用 c snapshot，实时目标保持 d。 |
| `fl_replace_target_notes` / `target_notes.py` | 同一目标绑定与命名菜单触发，加目标旧 notes SHA、响应和 fresh 声明。编辑 API 位于 `flpianoroll` 脚本环境，MIDI 脚本无执行入口。 |
| `fl_inspect_piano_bridge_state` | 后台 Win32 标题与窗体枚举，读取 Piano Roll 画面的步骤使用截图/OCR。进程内 `ui.getFocusedFormID/Caption` 可替代部分元数据，无法证明一个遮挡窗体的独立像素内容。 |
| `fl_get_piano_roll_state` / `fl_clear_request_queue` / `fl_get_piano_roll_info` | 读取桥接缓存、清队列或报告平台/快捷键为文件和服务端行为。这些接口与重新触发脚本是独立操作。 |
| `windows_ui.py` | 后台 Win32 枚举 PID/HWND/class/title、读 Edit 文本可继续作为窗口身份见证。`activate/require_foreground`、命中点校验、`pynput` 键鼠、截图 OCR、菜单选择和文件对话框用于 d。`ui.showWindow/setFocused` 只替代可由 FL 窗口 ID 描述的内部导航，未提供原生窗口 geometry、OS 文件对话框控件和完整文字读取。 |
