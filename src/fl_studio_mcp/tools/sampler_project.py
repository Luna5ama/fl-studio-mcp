"""Create new Sampler arrangements without touching a running FL Studio session."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    ValidationError,
    model_validator,
)

# Channel numbers are independent of the Pattern selector's 999 entries.
MAX_CHANNELS = 4096
Index = Annotated[int, Field(ge=0, le=MAX_CHANNELS - 1)]
Tick = Annotated[int, Field(ge=0, le=0x3FFFFFF)]
Length = Annotated[int, Field(gt=0, le=0x3FFFFFF)]
Level = Annotated[float, Field(ge=0, le=1)]
Key = Annotated[int, Field(ge=0, le=127)]
Name = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$")]
Effect = Literal[
    "clipper",
    "limiter",
    "room",
    "hall",
    "cloud",
    "echo",
    "lowpass",
    "highpass",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Label(_Model):
    name: Name
    color: str = Field(default="647780", pattern=r"^[0-9a-fA-F]{6}$", description="RRGGBB")


class PlaylistTrack(Label):
    """One Playlist row. Grouped rows follow the nearest ungrouped row above them."""

    group_with_above: bool = Field(default=False, description="Join the preceding row's group")
    height: float = Field(
        default=1.0, ge=0, le=8, description="Relative row height (1 is normal, 0 is minimum)"
    )


class Send(_Model):
    insert: int = Field(ge=1, le=125)
    level: Level = Field(description="FL send knob position, 0.8 is unity")


class StereoEnhancer(_Model):
    """Fruity Stereo Enhancer with the native integer control positions."""

    model_config = ConfigDict(frozen=True)
    kind: Literal["stereo_enhancer"]
    separation: int = Field(
        default=0, ge=-128, le=128, description="Negative widens, +128 sums to mono"
    )
    phase_offset: int = Field(
        default=0,
        ge=-256,
        le=256,
        description="Nonlinear FL knob. Positive delays right, +80 gives 43 samples at 44.1 kHz",
    )
    separation_first: bool = Field(default=True, description="Separate before phase offset")


class MixerTrack(Label):
    level: Level = 0.8
    effects: list[Effect | StereoEnhancer] = Field(default_factory=list, max_length=10)
    sends: list[Send] = Field(default_factory=list)


class KeyRegion(_Model):
    """Inclusive MIDI key range for a Sampler, whether played directly or through Layer."""

    low: Key
    high: Key

    @model_validator(mode="after")
    def check_bounds(self):
        if self.low > self.high:
            raise ValueError("Key region must start at or below its last key")
        return self


class Layer(Label):
    """Native FL Layer. One Piano Roll can play several Samplers or a keyboard split."""

    kind: Literal["layer"]
    group: Name = "Layers"
    children: list[Index] = Field(
        min_length=1,
        max_length=MAX_CHANNELS - 1,
        description="Distinct zero-based Sampler channel indices",
    )


class Channel(Label):
    kind: Literal["sampler"] = "sampler"
    key_region: KeyRegion | None = None
    path: str = Field(description="Absolute path of an existing local WAV")
    sha256: str | None = Field(
        default=None, pattern="^[a-fA-F0-9]{64}$", description="Optional digest of the source WAV"
    )
    insert: int = Field(ge=0, le=125)
    root: Key = 60
    volume: Level = 1.0
    release: int | None = Field(
        default=None,
        ge=100,
        le=65536,
        description="Raw FL volume envelope release. Omit for a one-shot. Sustain is full.",
    )
    group: Name = "Unsorted"


def _infer_sampler(value):
    # Earlier plans omitted kind. Validate just the intended instrument type
    # so errors on a Sampler do not also report missing Layer fields.
    if isinstance(value, dict) and "kind" not in value:
        return {**value, "kind": "sampler"}
    return value


Instrument = Annotated[
    Channel | Layer, Field(discriminator="kind"), BeforeValidator(_infer_sampler)
]


class Note(_Model):
    channel: Index
    time: Tick
    length: Length
    key: Key = 60
    velocity: int = Field(default=100, ge=1, le=128)
    pan: int = Field(default=64, ge=0, le=128)
    fine: int = Field(default=120, ge=0, le=240, description="10-cent steps, 120 is neutral")
    slide: bool = False


class Pattern(Label):
    notes: list[Note] = Field(min_length=1)


class Clip(_Model):
    pattern: int = Field(ge=1, le=999)
    track: int = Field(ge=1, le=500)
    start: Tick
    length: Length


class Point(_Model):
    time: Tick
    value: Level


class Automation(Label):
    target: Literal["channel_volume", "mixer_volume", "filter_cutoff"]
    indices: list[Index] = Field(min_length=1)
    track: int = Field(ge=1, le=500)
    starts: list[Tick] = Field(default_factory=lambda: [0], min_length=1)
    points: list[Point] = Field(min_length=2, description="In ticks relative to each clip start")

    @model_validator(mode="after")
    def check_time(self):
        ticks = [p.time for p in self.points]
        if ticks[0] or any(a >= b for a, b in zip(ticks, ticks[1:])):
            raise ValueError("Automation must start at zero, advance and end after zero")
        if any(a + ticks[-1] > b for a, b in zip(self.starts, self.starts[1:])):
            raise ValueError("Automation starts must be ordered, without overlap")
        return self


class Marker(_Model):
    time: Tick
    name: Name


class SamplerPlan(_Model):
    """All times are integer ticks. Indices are positions in the corresponding lists."""

    title: Name
    sample_paths: Literal["absolute", "relative"] = Field(
        default="absolute",
        description=(
            "Standalone FLP sample references. Relative mode requires all WAVs to be under "
            "the output directory. A ZIP always stores flat, project-local sample names."
        ),
    )
    bpm: float = Field(ge=10, le=522, description="Quarter notes per minute in 4/4")
    ppq: Literal[96, 192, 384, 768, 960] = 384
    channels: list[Instrument] = Field(min_length=1, max_length=MAX_CHANNELS)
    patterns: list[Pattern] = Field(min_length=1, max_length=999)
    clips: list[Clip] = Field(min_length=1)
    tracks: list[PlaylistTrack] = Field(min_length=1, max_length=500, description="One-based")
    mixer: list[MixerTrack] = Field(
        min_length=1, max_length=126, description="Master first, then numbered inserts"
    )
    automation: list[Automation] = Field(default_factory=list)
    markers: list[Marker] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_references(self):
        if self.tracks[0].group_with_above:
            raise ValueError("The first Playlist track has no track above it")
        if len(self.channels) + len(self.automation) > MAX_CHANNELS:
            raise ValueError(
                f"Too many instrument and automation channels (maximum {MAX_CHANNELS} combined)"
            )
        names = [c.name.casefold() for c in [*self.channels, *self.automation]]
        if len(names) != len(set(names)):
            raise ValueError("Channel names must be unique")
        for c in self.channels:
            if isinstance(c, Layer):
                if len(c.children) != len(set(c.children)) or any(
                    i >= len(self.channels) or not isinstance(self.channels[i], Channel)
                    for i in c.children
                ):
                    raise ValueError(f"Layer {c.name} needs distinct Sampler children")
            elif c.insert >= len(self.mixer):
                raise ValueError(f"Unknown mixer insert for {c.name}")
        for i, m in enumerate(self.mixer):
            destinations = [s.insert for s in m.sends]
            if len(destinations) != len(set(destinations)) or any(
                i == 0 or not i < dest < len(self.mixer) for dest in destinations
            ):
                raise ValueError("Sends must go from an insert to distinct later inserts")
        limit_ticks = 0x3FFFFFF
        for pattern in self.patterns:
            if any(n.time + n.length > limit_ticks for n in pattern.notes):
                raise ValueError("Note extends beyond the supported timeline")
            if any(note.channel >= len(self.channels) for note in pattern.notes):
                raise ValueError(f"Unknown instrument channel in {pattern.name}")
        for clip in self.clips:
            if clip.start + clip.length > limit_ticks:
                raise ValueError("Clip extends beyond the supported timeline")
            if clip.pattern > len(self.patterns) or clip.track > len(self.tracks):
                raise ValueError("Unknown Playlist track or pattern")
        linked = set()
        for lane in self.automation:
            if lane.starts[-1] + lane.points[-1].time > limit_ticks:
                raise ValueError("Automation extends beyond the supported timeline")
            if lane.track > len(self.tracks):
                raise ValueError(f"Unknown Playlist track for {lane.name}")
            for i in lane.indices:
                limit = len(self.channels) if lane.target == "channel_volume" else len(self.mixer)
                if i >= limit or (lane.target, i) in linked:
                    raise ValueError(f"Invalid or multiply linked target for {lane.name}")
                if lane.target == "filter_cutoff" and not any(
                    fx in ("lowpass", "highpass") for fx in self.mixer[i].effects
                ):
                    raise ValueError("Filter automation needs a filter on its target insert")
                linked.add((lane.target, i))
        return self


def _plan_error(exc: ValidationError) -> str:
    """Summarize repeated field errors without echoing a large input plan."""
    groups = {}
    for error in exc.errors(include_url=False, include_input=False, include_context=False):
        loc = error["loc"]
        if len(loc) > 2 and loc[0] == "channels" and loc[2] in ("sampler", "layer"):
            loc = (*loc[:2], *loc[3:])
        key = (tuple(None if isinstance(k, int) else k for k in loc), error["msg"])
        if key not in groups:
            where = "".join(f"[{k}]" if isinstance(k, int) else f".{k}" for k in loc)
            groups[key] = [f"{where[1:] or 'plan'}: {error['msg']}"[:240], 0]
        groups[key][1] += 1
    lines = [f"Invalid sampler plan (error count {exc.error_count()})"]
    for msg, count in list(groups.values())[:8]:
        lines.append(f"{msg} ({count} occurrences)" if count > 1 else msg)
    if len(groups) > 8:
        lines.append(f"... plus {len(groups) - 8} other error groups")
    return "\n".join(lines)


def create_project(plan_path: str, expected_sha256: str, output_path: str, fl_install_dir: str):
    from fl_studio_mcp.utils.sampler_flp import write_sampler_flp

    plan, out, install = map(Path, (plan_path, output_path, fl_install_dir))
    if not all(p.is_absolute() for p in (plan, out, install)):
        raise ValueError("Use absolute paths for the JSON plan, new FLP and FL installation")
    if out.suffix.lower() not in {".flp", ".zip"} or plan.suffix.lower() != ".json":
        raise ValueError("Expected a .json plan and a new .flp or .zip file")
    if not out.parent.is_dir():
        raise ValueError("Output directory must already exist")
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"Output already exists: {out}")
    data = plan.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256.lower():
        raise ValueError("Plan SHA256 mismatch")
    try:
        spec = SamplerPlan.model_validate_json(data.decode("utf-8-sig"))
    except ValidationError as exc:
        raise ValueError(_plan_error(exc)) from None
    return write_sampler_flp(spec, install, out)


def register_sampler_project_tools(mcp):
    @mcp.tool()
    def fl_get_sampler_project_schema() -> dict:
        """Return JSON Schema for fl_create_sampler_project. All musical times are ticks."""
        return SamplerPlan.model_json_schema()

    @mcp.tool()
    def fl_create_sampler_project(
        plan_path: str,
        expected_sha256: str,
        output_path: str,
        fl_install_dir: str,
    ) -> dict:
        """Build a NEW .flp or FL project .zip from a SHA256-bound plan and local WAVs.

        Uses the FL Studio 2026 factory templates and flpkit (Python 3.11+).
        Channel and Mixer indices start at 0, Pattern and Playlist tracks at 1.
        Supports native Sampler and Layer channels, key splits, slides, mixer sends, stock FX,
        automation clips and markers. All input paths must be absolute. Set sample_paths
        to "relative" for a relocatable FLP. A .zip output bundles the FLP with all
        WAVs at the archive root, rejecting basename collisions. Never overwrites or
        opens a project. Offline readback confirms file structure only.
        """
        try:
            return create_project(plan_path, expected_sha256, output_path, fl_install_dir)
        except (OSError, ValueError, RuntimeError, ImportError) as exc:
            return {"success": False, "error": str(exc)}

    @mcp.tool()
    def fl_render_project_background(
        project_path: str,
        expected_sha256: str,
        output_path: str,
        fl_install_dir: str,
        timeout_seconds: float = 300,
        allow_existing_host: StrictBool = False,
    ) -> dict:
        """Render a trusted, saved FLP to a new WAV on a private Windows desktop.

        Provide absolute paths and the FLP SHA256. By default FL must be closed.
        Set allow_existing_host=true to export in a separate process alongside an
        open session. Audio drivers and plugin resources may be shared. Uses native
        export settings at idle priority. Requires a temporary sibling copy. Never
        switches desktops or sends keyboard/mouse input. Only the new export process
        can be stopped on timeout. Existing projects and outputs are left alone.
        """
        from fl_studio_mcp.utils.background_render import render_project

        try:
            return render_project(
                project_path,
                expected_sha256,
                output_path,
                fl_install_dir,
                timeout_seconds,
                allow_existing_host=allow_existing_host,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            return {"success": False, "error": str(exc)}
