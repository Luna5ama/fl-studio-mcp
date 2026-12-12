# Offline Sampler projects and private WAV export

Use these tools to arrange playable Sampler instruments and native Piano Roll notes in a
new FL Studio project. They work without a live MIDI connection. The project writer
requires Python 3.11 or later, flpkit 0.8.1 and a local FL Studio 2026 installation with
matching **Basic** and **SFX transitions** templates. It checks the SHA-256 of each
supported factory template and any additional effect presets before using them.
An unsupported revision stops the write. No factory files are included here.

## Create a score

Call `fl_get_sampler_project_schema()` for the complete JSON Schema. This example
plays a four-beat note and slides it up seven semitones in the second half. Save the
JSON as UTF-8. Replace the sample path with an absolute path to a local WAV.

```json
{
  "title": "Night loop",
  "bpm": 128,
  "ppq": 384,
  "sample_paths": "relative",
  "channels": [
    {"name": "Bass", "path": "D:\\Music\\Night\\Sounds\\Bass.wav", "root": 60,
     "insert": 1, "release": 2400, "group": "Synth"}
  ],
  "mixer": [
    {"name": "Master", "effects": ["limiter"]},
    {"name": "Bass", "effects": ["lowpass"], "sends": [{"insert": 2, "level": 0.2}]},
    {"name": "Room", "effects": ["room"]}
  ],
  "tracks": [{"name": "Bass"}, {"name": "Motion"}],
  "patterns": [
    {"name": "Glide", "notes": [
      {"channel": 0, "key": 60, "time": 0, "length": 1536},
      {"channel": 0, "key": 67, "time": 768, "length": 384, "slide": true}
    ]}
  ],
  "clips": [{"track": 1, "pattern": 1, "start": 0, "length": 1536}],
  "automation": [
    {"name": "Open", "track": 2, "target": "filter_cutoff", "indices": [1],
     "points": [{"time": 0, "value": 0.45}, {"time": 1536, "value": 0.9}]}
  ],
  "markers": [{"time": 0, "name": "Loop"}]
}
```

- Times are integer ticks in 4/4. Each note is relative to its Pattern. Each automation
  point is relative to its clip. Use `starts` to repeat a lane without overlap.
- Channel and mixer indices start at zero. Mixer 0 is Master. Pattern numbers and
  Playlist tracks start at one. Colors are six hexadecimal digits in RGB order.
- A rack can contain up to 4096 channels in total. Count each Sampler, Layer and
  automation lane once. A project supports up to 999 distinct Patterns independently.
  A native test with 4096 channels verified direct notes, a Layer relay and a
  volume gate on the last four channels. Large racks can take longer to open.
- Repeated schema errors are grouped by field. The writer reports the first
  failing location and occurrence count for up to eight groups per request.
- Sampler `root` and note `key` are MIDI key numbers. Pan 64 is center. Fine pitch
  defaults to 120, with 10 cents per step. Omit `release` for one-shot playback.
  A supplied release is the raw FL volume-envelope value with full sustain.
- Levels are normalized knobs. Mixer level 0.8 is unity. Each insert goes to Master
  and can also send to distinct later inserts. The effect list accepts `clipper`,
  `limiter`, `room`, `hall`, `cloud`, `echo`, `lowpass`, and `highpass`. Reverbs are wet
  returns. Filter automation addresses the first filter on the specified insert.
  Other targets are `channel_volume` and `mixer_volume`.
- An effect can also be an object for Fruity Stereo Enhancer. For instance,
  `{"kind":"stereo_enhancer","separation":-18,"phase_offset":80,"separation_first":false}`
  delays the right channel then widens the result. Both knob positions are integers.
  Separation ranges from -128 to +128, with zero neutral and +128 mono.
  Phase offset ranges from -256 to +256. Positive values delay the right channel,
  negative values delay the left. The scale is nonlinear. A value of +80 gave 43
  samples at 44.1 kHz in a native impulse test. Both knobs default to zero and
  `separation_first` defaults to true. The generated effect remains editable in FL.
- Each Sampler can include a `sha256` for its WAV. Use it for reproducible builds.

### Play several Samplers from a single Piano Roll

Add a channel with `"kind": "layer"` and list its zero-based child channel indices.
Children must be distinct Samplers. They keep their own level, root, envelope,
mixer insert and sample. The Layer needs no WAV. It can precede its children
or follow them.

```json
{
  "channels": [
    {"name": "Keys", "kind": "layer", "children": [1, 2]},
    {"name": "Low", "insert": 1, "root": 48, "key_region": {"low": 0, "high": 59},
     "path": "D:\\Music\\Night\\Sounds\\Low.wav"},
    {"name": "High", "insert": 2, "root": 72, "key_region": {"low": 60, "high": 127},
     "path": "D:\\Music\\Night\\Sounds\\High.wav"}
  ]
}
```

Use `"channel": 0` on the notes to play this split. Both ends of each key
region are inclusive. Equal bounds assign one key. Overlapping regions stack
voices. Omitting `key_region` keeps the unrestricted factory keyboard. The
range also applies when playing the Sampler directly. A note outside every
child's region will be silent. Put a slide and its sounding note on the
same Layer to cross a split. In FL Studio 2026 the slide bends the already
sounding child through the boundary. A slide sent directly to a restricted
Sampler can be dropped if its destination lies outside the region. Give
independently bending lines separate controllers. The writer verifies
channel types, child links, keyboard regions and sample assignments after saving.

## Organize the Playlist

Use an empty header or a musical track as the parent. Set
`"group_with_above": true` on each following row in the same group.
The first row cannot have a parent. An ungrouped row starts a new section.
Every row counts toward the one-based track numbers, including empty ones.
`height` is a multiplier, with 1.0 as the default, 0 at minimum height
and 8 as the writer's upper limit. The writer verifies names, colors,
groups and heights for all declared Playlist rows after serialization.

```json
{
  "tracks": [
    {"name": "DRUMS", "height": 0.6, "color": "EC6C5E"},
    {"name": "Kick", "group_with_above": true},
    {"name": "Hats", "group_with_above": true, "height": 0.75},
    {"name": "Bass"}
  ]
}
```

## Create the project

Call `fl_create_sampler_project(plan_path, expected_sha256, output_path, fl_install_dir)`.
Give absolute paths, an existing destination directory and a fresh output name.
The expected hash covers the JSON file's exact bytes, including any BOM. On PowerShell
use `(Get-FileHash -Algorithm SHA256 -LiteralPath $plan).Hash`.

- For `D:\Music\Night\Night.flp`, relative mode stores `Sounds\Bass.wav`. Keep the
  whole directory together. Every WAV must be inside the project directory.
  The default mode embeds absolute references to existing files.
- For `D:\Music\Night.zip`, the writer places `Night.flp` and all distinct WAVs at
  the archive root. This overrides the standalone path mode. Different files with
  the same case-insensitive basename are rejected. Each member is read back and
  compared to its input hash. Extract the archive before private rendering.
- The result reports SHA-256, counts and the end position. Offline readback checks
  the channel assignments, samples, notes, slide flags, automation point data and
  Playlist timings. Check sound and plugin availability with a real render.

## Render without taking focus

On Windows, call
`fl_render_project_background(project_path, expected_sha256, output_path, fl_install_dir, timeout_seconds=300, allow_existing_host=False)`.
Supply a trusted local FLP, its SHA-256, an unused absolute WAV path and the directory
containing FL64.exe. The timeout range is 1–7200 seconds. All paths must be absolute.

By default the renderer refuses to start if FL Studio is running. Set the boolean
`allow_existing_host` to true to leave a session open and start an independent
export process. The result reports the number of FL hosts seen before launch in
`existing_hosts`. The limit of one private render per Windows session still
applies. The tool never uses a running host to load or export the project.
[Concurrent FL instances](https://support.image-line.com/action/knowledgebase?ans=18)
can share driver and graphics resources. Driver availability can affect exports.

The renderer creates a temporary sibling FLP to preserve local sample references, then launches
the native CLI export at idle priority on a new Win32 desktop. It never switches
desktops or sends input. An export that needs a dialog can time out. The timeout
handler targets only the newly created export process. The source directory must be
writable. A private desktop isolates windows. Plugins retain their normal filesystem access.
Only render projects and effects you trust.

The CLI uses FL's export defaults. The tool validates complete WAV frames and reports
the actual format, duration, digest, process ID and observed window counts. These
counts are sampled for the FL process. They do not cover independent plugin processes.
For interactive format selection or an open project, use `fl_export_wav` only when
visible UI interaction is acceptable.

## Local checks

Set `FL_STUDIO_INSTALL_DIR` to the installation directory and run
`python -m pytest tests/test_sampler_project.py tests/test_background_render.py`.
The factory test writes new files in a temporary directory. Process and timeout tests
use doubles, so the test suite does not need an interactive FL session.
