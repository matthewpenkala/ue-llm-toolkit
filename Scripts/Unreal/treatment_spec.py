"""Briefs, treatment components and native track plans for treatment exploration.

A treatment is a small set of *components* drawn from a shared vocabulary of shot
controls (camera approach, letterform convergence, a flag sweeping the key light ...).
Each component turns a few artist-facing parameters into ordinary Sequencer keys on
named stage roles, timed against the brief's named beats. A treatment compiles to a
native track plan that an Unreal commandlet authors as a new, separately saved Level
Sequence take. Hybrids reuse components from parent takes, so a combination keeps an
explicit lineage and every parent take remains available.

This module is standard-library only so it runs in host Python and in Unreal's Python.
"""

import copy
import hashlib
import json
import math
import re
from fractions import Fraction

BRIEF_SCHEMA = "ue-llm-toolkit.treatment-brief.v1"
PASS_SCHEMA = "ue-llm-toolkit.treatment-pass.v1"
PLAN_SCHEMA = "ue-llm-toolkit.treatment-native-plan.v1"
# Bump when a component's keys change for the same parameters, so takes compiled before and
# after the change stay distinguishable in their provenance.
VOCABULARY_VERSION = 2

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
TAKE_ID = re.compile(r"[0-9]{2}-[A-Z][A-Za-z0-9]{0,15}")
TIME_REF = re.compile(r"(?P<beat>[A-Za-z][A-Za-z0-9_]{0,31})(?:(?P<sign>[+-])(?P<offset>[0-9]{1,6}))?")
GAME_FOLDER = re.compile(r"/Game(?:/[A-Za-z0-9_]+)+")
ASSET = re.compile(r"/(?:Game|Engine)(?:/[\w-]+)+\.[\w-]+")
INTERPOLATIONS = ("cubic", "linear", "constant")
TANGENTS = ("auto", "smart_auto", "user", "break")
MAX_KEYS_PER_CHANNEL = 64
MAX_COMPONENTS = 12
MAX_TREATMENTS = 8


class SpecError(ValueError):
    """A brief, pass, treatment or plan cannot be used as written."""


def require(condition, message):
    if not condition:
        raise SpecError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def exact_fields(obj, required, optional=(), label="record"):
    require(isinstance(obj, dict), f"{label} must be an object")
    keys = set(obj)
    missing = set(required) - keys
    extra = keys - set(required) - set(optional)
    require(not missing, f"{label} is missing {', '.join(sorted(missing))}")
    require(not extra, f"{label} has unknown fields {', '.join(sorted(extra))}")


def integer(value, label, minimum=-(2**31), maximum=2**31 - 1):
    require(type(value) is int and minimum <= value <= maximum, f"{label} must be an integer in [{minimum}, {maximum}]")
    return value


def number(value, label, minimum=None, maximum=None):
    require(type(value) in (int, float) and math.isfinite(value), f"{label} must be a finite number")
    require(minimum is None or value >= minimum, f"{label} must be >= {minimum}")
    require(maximum is None or value <= maximum, f"{label} must be <= {maximum}")
    return float(value)


def text(value, label, limit=2000):
    require(isinstance(value, str) and value.strip() and len(value) <= limit, f"{label} must be nonempty text")
    return value


def rate(record, label):
    exact_fields(record, ("numerator", "denominator"), label=label)
    integer(record["numerator"], f"{label} numerator", 1)
    integer(record["denominator"], f"{label} denominator", 1)
    return Fraction(record["numerator"], record["denominator"])


def ticks_per_frame(display_rate, tick_resolution):
    ratio = rate(tick_resolution, "tick_resolution") / rate(display_rate, "display_rate")
    require(ratio.denominator == 1 and ratio >= 1, "tick_resolution must be a whole multiple of display_rate")
    return ratio.numerator


# --------------------------------------------------------------------------- brief


PROTECTED_KINDS = {
    # Machine-checkable against the measured take (see treatment_metrics):
    "not_legible_before": ("beat",),           # title must not be readable before this beat (minus tolerance)
    "legible_by": ("beat",),                    # title readable at or before this beat (plus tolerance)
    "legible_hold": ("min_frames",),            # readable for at least N frames up to the end of the range
    "peak_motion_near": ("beat",),              # the strongest visual change lands within tolerance of beat
    # Recorded for human review; carried into every take's checklist:
    "note": ("text",),
}


def validate_protected(items, beats):
    require(isinstance(items, list) and len(items) <= 32, "protected must be a list of at most 32 qualities")
    seen = set()
    for item in items:
        require(isinstance(item, dict) and isinstance(item.get("kind"), str) and item["kind"] in PROTECTED_KINDS,
                f"protected kind must be one of {', '.join(sorted(PROTECTED_KINDS))}")
        needed = PROTECTED_KINDS[item["kind"]]
        exact_fields(item, ("id", "kind", *needed), ("tolerance_frames", "why"), label=f"protected {item.get('id')}")
        require(isinstance(item["id"], str) and NAME.fullmatch(item["id"]) and item["id"] not in seen,
                "protected ids must be unique identifiers")
        seen.add(item["id"])
        if "beat" in item:
            require(isinstance(item["beat"], str) and item["beat"] in beats,
                    f"protected {item['id']} names unknown beat {item['beat']!r}")
        if "min_frames" in item:
            integer(item["min_frames"], f"protected {item['id']} min_frames", 1, 100000)
        if "tolerance_frames" in item:
            integer(item["tolerance_frames"], f"protected {item['id']} tolerance_frames", 0, 1000)
        if "text" in item:
            text(item["text"], f"protected {item['id']} text")
        if "why" in item:
            text(item["why"], f"protected {item['id']} why")


def validate_brief(brief):
    """Validate a brief. Beats must already be resolved to integer display frames."""
    exact_fields(brief, ("schema", "shot", "intent", "display_rate", "tick_resolution", "frame_range", "beats",
                         "protected", "stage"),
                 ("title_text", "references", "audio", "notes"), label="brief")
    require(brief["schema"] == BRIEF_SCHEMA, f"brief schema must be {BRIEF_SCHEMA}")
    require(isinstance(brief["shot"], str) and NAME.fullmatch(brief["shot"]), "shot must be an identifier")
    text(brief["intent"], "intent")
    ticks_per_frame(brief["display_rate"], brief["tick_resolution"])
    frame_range = brief["frame_range"]
    exact_fields(frame_range, ("start_frame", "end_frame_exclusive"), label="frame_range")
    start = integer(frame_range["start_frame"], "start_frame", -100000, 100000)
    end = integer(frame_range["end_frame_exclusive"], "end_frame_exclusive", -100000, 100000)
    require(end - start >= 2, "frame_range must contain at least two frames")
    beats = brief["beats"]
    require(isinstance(beats, dict) and beats, "beats must name at least one frame")
    for name, frame in beats.items():
        require(isinstance(name, str) and NAME.fullmatch(name) and name not in ("start", "end"),
                f"Beat names must be identifiers other than start/end: {name!r}")
        integer(frame, f"beat {name}")
        require(start <= frame < end, f"beat {name} lies outside the frame range")
    validate_protected(brief["protected"], {**beats, "start": start, "end": end})
    if "title_text" in brief:
        text(brief["title_text"], "title_text", 64)
    for reference in brief.get("references", []):
        exact_fields(reference, ("note",), ("path", "url", "sha256"), label="reference")
        text(reference["note"], "reference note")
        require(("path" in reference) != ("url" in reference), "A reference needs one path or url")
    if "audio" in brief:
        exact_fields(brief["audio"], ("path", "origin_frame"), ("sha256", "detected"), label="audio")
        integer(brief["audio"]["origin_frame"], "audio origin_frame")
        if "sha256" in brief["audio"]:
            sha256 = brief["audio"]["sha256"]
            require(isinstance(sha256, str) and re.fullmatch(r"[0-9a-f]{64}", sha256),
                    "audio.sha256 must be a lowercase SHA-256 digest")
    validate_stage(brief["stage"])
    return brief


def beat_table(brief):
    frame_range = brief["frame_range"]
    return {"start": frame_range["start_frame"], "end": frame_range["end_frame_exclusive"] - 1, **brief["beats"]}


def resolve_time(value, beats, label):
    """Resolve an integer frame or 'beat', 'beat+N', 'beat-N' to an integer display frame."""
    if type(value) is int:
        return value
    require(isinstance(value, str), f"{label} must be a frame number or a beat reference")
    match = TIME_REF.fullmatch(value.replace(" ", ""))
    require(match is not None, f"{label}: cannot parse time reference {value!r}")
    require(match["beat"] in beats, f"{label}: unknown beat {match['beat']!r}")
    offset = int(match["offset"] or 0) * (-1 if match["sign"] == "-" else 1)
    return beats[match["beat"]] + offset


# --------------------------------------------------------------------------- stage

ROLE_KINDS = ("camera", "text3d_glyphs", "text3d", "spot_light", "rect_light", "directional_light", "mesh")
STAGE_FIELDS = ("map", "preset", "content_path", "roles")


def vector(value, label, size=3):
    require(isinstance(value, list) and len(value) == size, f"{label} must be a list of {size} numbers")
    return [number(v, f"{label}[{i}]") for i, v in enumerate(value)]


def validate_role(name, role):
    require(isinstance(role, dict) and role.get("kind") in ROLE_KINDS,
            f"role {name} kind must be one of {', '.join(ROLE_KINDS)}")
    exact_fields(role, ("kind", "location", "rotation"),
                 ("scale", "settings", "label", "actor_label"), label=f"role {name}")
    vector(role["location"], f"role {name} location")
    vector(role["rotation"], f"role {name} rotation (roll, pitch, yaw degrees)")
    if "scale" in role:
        vector(role["scale"], f"role {name} scale")
    if "actor_label" in role:
        text(role["actor_label"], f"role {name} actor_label", 128)
    settings = role.get("settings", {})
    require(isinstance(settings, dict), f"role {name} settings must be an object")
    for key, value in settings.items():
        require(isinstance(key, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,47}", key),
                f"role {name} setting names must be snake_case identifiers")
        require(isinstance(value, (str, int, float, bool, list)),
                f"role {name} setting {key} must be a scalar or a list")


def validate_stage(stage):
    exact_fields(stage, STAGE_FIELDS, ("sound", "notes", "build"), label="stage")
    for name in ("map", "preset"):
        require(isinstance(stage[name], str) and ASSET.fullmatch(stage[name]) and stage[name].startswith("/Game/"),
                f"stage {name} must be a canonical /Game/Folder/Asset.Asset path")
    if "sound" in stage:
        require(isinstance(stage["sound"], str) and ASSET.fullmatch(stage["sound"]) and stage["sound"].startswith("/Game/"),
                "stage sound must be a /Game/Folder/Asset.Asset path")
    require(isinstance(stage["content_path"], str) and GAME_FOLDER.fullmatch(stage["content_path"]),
            "stage content_path must be a /Game folder for new takes")
    roles = stage["roles"]
    require(isinstance(roles, dict) and "camera" in roles, "stage roles must include a camera")
    labels = {}
    for name, role in roles.items():
        require(isinstance(name, str) and NAME.fullmatch(name), f"Role names must be identifiers: {name!r}")
        validate_role(name, role)
        label = role.get("actor_label", name)
        require(label not in labels, f"Stage roles {labels.get(label)} and {name} share actor label {label!r}")
        labels[label] = name
    glyph_prefixes = {role.get("actor_label", name): name for name, role in roles.items()
                      if role["kind"] == "text3d_glyphs"}
    for label, name in labels.items():
        if roles[name]["kind"] == "text3d_glyphs":
            continue
        match = re.fullmatch(r"(.+)_G[0-9]{2}", label)
        require(not match or match.group(1) not in glyph_prefixes,
                f"Stage role {name} uses glyph actor label {label!r}; assign it a separate actor label")
    require(roles["camera"]["kind"] == "camera", "The camera role must be a camera")


# --------------------------------------------------------------------------- keys and shapes


def key(frame, value, interp="cubic", tangent="auto"):
    """A native key in display frames. User tangents are always flat (zero slope)."""
    return {"frame": int(frame), "value": float(value), "interp": interp, "tangent": tangent}


def flat(frame, value):
    return key(frame, value, "cubic", "user")


def hold(frame, value):
    return key(frame, value, "constant", "auto")


def ease_keys(t0, v0, t1, v1, shape):
    """Move from v0 to v1 between frames t0 < t1 with an animator's key pattern.

    in_out  two flat keys: a gentle start and a gentle arrival
    out     fast departure, long deceleration into v1 (the 'long tail' approach)
    in      slow departure accelerating into v1 (an arrival that hits)
    linear  constant speed
    """
    require(t1 > t0, "An ease needs its end after its start")
    span, delta = t1 - t0, v1 - v0
    if shape == "in_out":
        return [flat(t0, v0), flat(t1, v1)]
    if shape == "linear":
        return [key(t0, v0, "linear"), key(t1, v1, "linear")]
    if shape == "out":
        mid = t0 + max(1, round(span * 0.3))
        return [flat(t0, v0)] + ([key(mid, v0 + delta * 0.72)] if t0 < mid < t1 else []) + [flat(t1, v1)]
    if shape == "in":
        mid = t0 + max(1, round(span * 0.7))
        return [flat(t0, v0)] + ([key(mid, v0 + delta * 0.28)] if t0 < mid < t1 else []) + [key(t1, v1)]
    raise SpecError(f"Unknown ease shape {shape!r}")


def snap_keys(t_land, v_from, v_to, lead, overshoot, settle, approach="in"):
    """Arrive at v_to on t_land with speed, pass it by `overshoot` x the travel, then settle.

    The landing key keeps an automatic tangent so the motion is still moving on the beat.
    """
    require(lead >= 2 and settle >= 2, "A snap needs at least two frames of lead and settle")
    keys = ease_keys(t_land - lead, v_from, t_land, v_to, approach)
    if overshoot:
        past = v_to + (v_to - v_from) * overshoot
        bounce = max(1, settle // 3)
        keys += [key(t_land + bounce, past), flat(t_land + settle, v_to)]
    else:
        keys[-1] = flat(t_land, v_to)
    return keys


# --------------------------------------------------------------------------- components


class Param:
    def __init__(self, name, kind, default, doc, *, minimum=None, maximum=None, unit=None, choices=None):
        self.name, self.kind, self.default, self.doc = name, kind, default, doc
        self.minimum, self.maximum, self.unit, self.choices = minimum, maximum, unit, choices

    def resolve(self, value, beats, label):
        if self.kind == "time":
            return resolve_time(value, beats, label)
        if self.kind == "choice":
            require(any(type(value) is type(c) and value == c for c in self.choices),
                    f"{label} must be one of {', '.join(map(str, self.choices))}")
            return value
        if self.kind == "int":
            low = -(2**31) if self.minimum is None else self.minimum
            high = 2**31 - 1 if self.maximum is None else self.maximum
            return integer(value, label, low, high)
        if self.kind == "bool":
            require(type(value) is bool, f"{label} must be true or false")
            return value
        return number(value, label, self.minimum, self.maximum)

    def describe(self):
        info = {"kind": self.kind, "default": self.default, "doc": self.doc}
        for field in ("minimum", "maximum", "unit", "choices"):
            if getattr(self, field) is not None:
                info[field] = getattr(self, field)
        return info


class Component:
    def __init__(self, name, summary, roles, qualities, params, build):
        self.name, self.summary, self.roles, self.qualities = name, summary, roles, qualities
        self.params = {p.name: p for p in params}
        self.build = build

    def describe(self):
        return {"summary": self.summary, "roles": self.roles, "qualities": self.qualities,
                "params": {name: p.describe() for name, p in self.params.items()}}


COMPONENTS = {}


def component(name, summary, *, roles, qualities, params):
    def register(build):
        require(name not in COMPONENTS, f"Duplicate component {name}")
        COMPONENTS[name] = Component(name, summary, roles, qualities, params, build)
        return build
    return register


class Context:
    """What a component may read while it writes keys."""

    def __init__(self, brief, stage):
        self.brief = brief
        self.stage = stage
        self.beats = beat_table(brief)
        self.start = brief["frame_range"]["start_frame"]
        self.end_exclusive = brief["frame_range"]["end_frame_exclusive"]
        self.title_text = brief.get("title_text")

    def role(self, name, kind=None):
        roles = self.stage["roles"]
        require(name in roles, f"The stage has no {name!r} role")
        require(kind is None or roles[name]["kind"] in (kind if isinstance(kind, tuple) else (kind,)),
                f"Role {name!r} must be a {kind}")
        return roles[name]

    def setting(self, role, name, default):
        return self.role(role).get("settings", {}).get(name, default)

    def subject_distance(self, role):
        """Distance from the camera's rest location to a role's rest location (cm)."""
        camera, subject = self.role("camera")["location"], self.role(role)["location"]
        return math.dist(camera, subject)


class Output:
    """Channels and static settings written by one component."""

    def __init__(self):
        self.channels = {}
        self.settings = {}

    def animate(self, role, address, keys):
        token = (role, address)
        require(token not in self.channels, f"A component wrote {role}.{address} twice")
        self.channels[token] = keys

    def set(self, role, setting, value):
        self.settings[(role, setting)] = value


# --------------------------------------------------------------------------- treatments and passes

ORIGIN_KINDS = ("proposal", "variation", "hybrid")
AUTHORS = ("agent", "director", "artist")


def validate_origin(origin, label):
    require(isinstance(origin, dict) and origin.get("kind") in ORIGIN_KINDS,
            f"{label} origin kind must be one of {', '.join(ORIGIN_KINDS)}")
    if origin["kind"] == "proposal":
        exact_fields(origin, ("kind", "by"), ("note",), label=f"{label} origin")
    else:
        exact_fields(origin, ("kind", "by", "parents", "reason"), ("direction", "render_feedback"),
                     label=f"{label} origin")
        require(isinstance(origin["parents"], list) and origin["parents"]
                and all(isinstance(p, str) and TAKE_ID.fullmatch(p) for p in origin["parents"])
                and len(set(origin["parents"])) == len(origin["parents"]),
                f"{label} parents must be distinct take ids such as 01-B")
        require(origin["kind"] != "hybrid" or len(origin["parents"]) >= 2, f"{label}: a hybrid needs two or more parents")
        require(origin["kind"] != "variation" or len(origin["parents"]) == 1, f"{label}: a variation has one parent")
        text(origin["reason"], f"{label} reason")
        if "direction" in origin:
            text(origin["direction"], f"{label} direction reference", 300)
        if "render_feedback" in origin:
            feedback = origin["render_feedback"]
            exact_fields(feedback, ("check", "sources"), label=f"{label} render feedback")
            text(feedback["check"], f"{label} render feedback check", 80)
            sources = feedback["sources"]
            require(isinstance(sources, list) and 1 <= len(sources) <= len(origin["parents"]),
                    f"{label} render feedback needs one or more parent sources")
            takes = set()
            for source in sources:
                exact_fields(source, ("take", "metrics_sha256", "render_sha256"), label=f"{label} feedback source")
                take = source["take"]
                require(isinstance(take, str) and take in origin["parents"] and take not in takes,
                        f"{label} feedback sources must name distinct parent takes")
                takes.add(take)
                for field in ("metrics_sha256", "render_sha256"):
                    require(isinstance(source[field], str) and re.fullmatch(r"[0-9a-f]{64}", source[field]),
                            f"{label} feedback source {field} must be a SHA-256 digest")
    require(origin["by"] in AUTHORS, f"{label} origin.by must be one of {', '.join(AUTHORS)}")
    if "note" in origin:
        text(origin["note"], f"{label} note")


def validate_component_use(use, label):
    exact_fields(use, ("use",), ("params", "from", "why"), label=label)
    require(isinstance(use["use"], str) and use["use"] in COMPONENTS,
            f"{label}: unknown component {use['use']!r}. Known: {', '.join(sorted(COMPONENTS))}")
    params = use.get("params", {})
    require(isinstance(params, dict), f"{label} params must be an object")
    unknown = set(params) - set(COMPONENTS[use["use"]].params)
    require(not unknown, f"{label}: unknown params {', '.join(sorted(unknown))} for {use['use']}")
    if "from" in use:
        exact_fields(use["from"], ("take", "component"), label=f"{label} from")
        require(isinstance(use["from"]["take"], str) and TAKE_ID.fullmatch(use["from"]["take"]),
                f"{label} from.take must be a take id")
        integer(use["from"]["component"], f"{label} from.component", 0, MAX_COMPONENTS - 1)
    if "why" in use:
        text(use["why"], f"{label} why")


def validate_treatment(treatment, label="treatment"):
    exact_fields(treatment, ("id", "name", "intent", "components", "origin"), ("mechanism", "watch_for"), label=label)
    require(isinstance(treatment["id"], str) and re.fullmatch(r"[A-Z][A-Za-z0-9]{0,15}", treatment["id"]),
            f"{label} id must start with a capital letter (A, B, Hyb1 ...)")
    text(treatment["name"], f"{label} name", 80)
    text(treatment["intent"], f"{label} intent")
    if "mechanism" in treatment:
        text(treatment["mechanism"], f"{label} mechanism", 600)
    if "watch_for" in treatment:
        text(treatment["watch_for"], f"{label} watch_for", 600)
    components = treatment["components"]
    require(isinstance(components, list) and 1 <= len(components) <= MAX_COMPONENTS,
            f"{label} needs 1 to {MAX_COMPONENTS} components")
    for index, use in enumerate(components):
        validate_component_use(use, f"{label} component {index}")
    validate_origin(treatment["origin"], label)
    if treatment["origin"]["kind"] == "variation":
        require(any(use.get("from", {}).get("take") == treatment["origin"]["parents"][0] for use in components),
                f"{label}: a variation must reuse at least one component of its parent")
    if treatment["origin"]["kind"] == "hybrid":
        sources = {use["from"]["take"] for use in components if "from" in use}
        require(len(sources) >= 2 and sources <= set(treatment["origin"]["parents"]),
                f"{label}: a hybrid must draw components from at least two of its declared parents")


def validate_pass(plan, brief_sha256=None):
    exact_fields(plan, ("schema", "pass", "question", "treatments"), ("brief_sha256", "notes", "divergence"),
                 label="pass")
    require(plan["schema"] == PASS_SCHEMA, f"pass schema must be {PASS_SCHEMA}")
    integer(plan["pass"], "pass number", 1, 99)
    text(plan["question"], "pass question")
    if brief_sha256 is not None:
        require(plan.get("brief_sha256") == brief_sha256, "The pass was planned against a different brief")
    treatments = plan["treatments"]
    require(isinstance(treatments, list) and 1 <= len(treatments) <= MAX_TREATMENTS,
            f"A pass holds 1 to {MAX_TREATMENTS} treatments")
    require(all(isinstance(t, dict) and isinstance(t.get("id"), str) for t in treatments),
            "Every treatment needs a string id")
    ids = [t["id"] for t in treatments]
    require(len(ids) == len(set(ids)), "Treatment ids must be unique within a pass")
    for t in treatments:
        validate_treatment(t, f"treatment {t.get('id')}")
    if "divergence" in plan:
        require(plan["divergence"] in ("enforced", "waived"), "divergence must be enforced or waived")
    return plan


def take_id(pass_number, treatment_id):
    return f"{pass_number:02d}-{treatment_id}"


# --------------------------------------------------------------------------- compile


def resolved_params(component_def, use, beats, label):
    params = {}
    supplied = use.get("params", {})
    for name, param in component_def.params.items():
        value = supplied.get(name, param.default)
        params[name] = param.resolve(value, beats, f"{label}.{name}")
    return params


def compile_component(use, ctx, label):
    definition = COMPONENTS[use["use"]]
    params = resolved_params(definition, use, ctx.beats, label)
    for role in definition.roles:
        ctx.role(role)
    out = Output()
    definition.build(params, ctx, out)
    for (role, address), keys in out.channels.items():
        validate_keys(keys, ctx, f"{label} {role}.{address}")
    return params, out


def validate_keys(keys, ctx, label):
    require(isinstance(keys, list) and 1 <= len(keys) <= MAX_KEYS_PER_CHANNEL, f"{label}: 1 to {MAX_KEYS_PER_CHANNEL} keys")
    for k in keys:
        exact_fields(k, ("frame", "value", "interp", "tangent"), label=f"{label} key")
        integer(k["frame"], f"{label} key frame")
    frames = [k["frame"] for k in keys]
    require(frames == sorted(frames) and len(set(frames)) == len(frames), f"{label}: key frames must strictly increase")
    for k in keys:
        require(ctx.start <= k["frame"] < ctx.end_exclusive, f"{label}: key at frame {k['frame']} is outside the range")
        require(k["interp"] in INTERPOLATIONS and k["tangent"] in TANGENTS, f"{label}: invalid interpolation")
        number(k["value"], f"{label} value")


def take_sequence(brief, take_number):
    """Native take naming: <Shot>_<NNN> in one folder parses as takes of one shot in Sequencer."""
    integer(take_number, "take number", 1, 999)
    name = f"{brief['shot']}_{take_number:03d}"
    return f"{brief['stage']['content_path']}/{name}.{name}"


def compile_treatment(treatment, brief, pass_number, take_number):
    """Compile one treatment into a native track plan for the Unreal author."""
    validate_treatment(treatment)
    ctx = Context(brief, brief["stage"])
    channels, settings, owners, components = {}, {}, {}, []
    for index, use in enumerate(treatment["components"]):
        label = f"{treatment['id']}.{index}:{use['use']}"
        params, out = compile_component(use, ctx, label)
        claims = []
        for token, keys in out.channels.items():
            require(token not in owners, f"{label} and {owners.get(token)} both animate {token[0]}.{token[1]}. "
                                         "Drop one, or give one of them a different role or channel.")
            owners[token] = label
            channels[token] = keys
            claims.append(f"{token[0]}.{token[1]}")
        for token, value in out.settings.items():
            require(token not in owners, f"{label} and {owners.get(token)} both set {token[0]}.{token[1]}")
            owners[token] = label
            settings[token] = value
            claims.append(f"{token[0]}.{token[1]}=")
        components.append({"index": index, "use": use["use"], "params": params, "claims": sorted(claims),
                           "qualities": COMPONENTS[use["use"]].qualities,
                           **({"from": use["from"]} if "from" in use else {})})
    roles = sorted({role for role, _ in channels} | {role for role, _ in settings} | {"camera"})
    bindings = []
    for role in roles:
        spec = ctx.role(role)
        bindings.append({
            "role": role, "kind": spec["kind"], "actor_label": spec.get("actor_label", role),
            "settings": {name: value for (r, name), value in sorted(settings.items()) if r == role},
            "channels": {address: keys for (r, address), keys in sorted(channels.items()) if r == role},
        })
    tid = take_id(pass_number, treatment["id"])
    plan = {
        "schema": PLAN_SCHEMA,
        "take": tid,
        "take_number": take_number,
        "sequence": take_sequence(brief, take_number),
        "map": brief["stage"]["map"],
        "display_rate": brief["display_rate"],
        "tick_resolution": brief["tick_resolution"],
        "frame_range": brief["frame_range"],
        "camera_role": "camera",
        "sound": brief["stage"].get("sound"),
        "audio_origin_frame": brief.get("audio", {}).get("origin_frame", 0),
        "bindings": bindings,
        "provenance": {"treatment": treatment["id"], "name": treatment["name"], "intent": treatment["intent"],
                       "origin": treatment["origin"], "components": components,
                       "treatment_sha256": digest(treatment), "beats": ctx.beats,
                       "vocabulary_version": VOCABULARY_VERSION},
    }
    validate_plan(plan)
    return plan


def validate_plan(plan):
    exact_fields(plan, ("schema", "take", "take_number", "sequence", "map", "display_rate", "tick_resolution",
                        "frame_range", "camera_role", "sound", "audio_origin_frame", "bindings", "provenance"),
                 label="native plan")
    require(plan["schema"] == PLAN_SCHEMA, f"plan schema must be {PLAN_SCHEMA}")
    require(isinstance(plan["take"], str) and TAKE_ID.fullmatch(plan["take"]), "plan take must be a take id")
    integer(plan["take_number"], "take number", 1, 999)
    for name in ("sequence", "map"):
        require(isinstance(plan[name], str) and ASSET.fullmatch(plan[name]) and plan[name].startswith("/Game/"),
                f"plan {name} must be a /Game object path")
    ticks_per_frame(plan["display_rate"], plan["tick_resolution"])
    frame_range = plan["frame_range"]
    exact_fields(frame_range, ("start_frame", "end_frame_exclusive"), label="plan frame_range")
    start = integer(frame_range["start_frame"], "plan start_frame", -100000, 100000)
    end = integer(frame_range["end_frame_exclusive"], "plan end_frame_exclusive", -100000, 100000)
    require(end - start >= 2, "plan frame_range must contain at least two frames")
    require(plan["sound"] is None or (isinstance(plan["sound"], str) and ASSET.fullmatch(plan["sound"])),
            "plan sound must be an asset path or null")
    integer(plan["audio_origin_frame"], "audio_origin_frame")
    require(isinstance(plan["camera_role"], str), "plan camera_role must be a role name")
    bindings = plan["bindings"]
    require(isinstance(bindings, list) and bindings and all(isinstance(b, dict) for b in bindings),
            "plan bindings must be a nonempty list of objects")
    for binding in bindings:
        exact_fields(binding, ("role", "kind", "actor_label", "settings", "channels"), label=f"binding {binding.get('role')}")
        require(isinstance(binding["role"], str) and NAME.fullmatch(binding["role"]), "binding role must be a role name")
        require(binding["kind"] in ROLE_KINDS, f"binding {binding['role']} has an unknown kind")
        text(binding["actor_label"], f"binding {binding['role']} actor_label", 128)
        require(isinstance(binding["channels"], dict) and isinstance(binding["settings"], dict),
                f"binding {binding['role']} channels and settings must be objects")
        native = NATIVE.get(binding["kind"], {})
        span = type("Span", (), {"start": start, "end_exclusive": end})
        for address, keys in binding["channels"].items():
            require(address in native, f"{binding['kind']} has no native channel {address!r}")
            require(isinstance(keys, list) and all(isinstance(k, dict) and type(k.get("frame")) is int for k in keys),
                    f"{binding['role']}.{address} keys must be objects with integer frames")
            validate_keys(keys, span, f"{binding['role']}.{address}")
        for setting, value in binding["settings"].items():
            require(setting in SETTINGS.get(binding["kind"], {}), f"{binding['kind']} has no take setting {setting!r}")
            number(value, f"{binding['role']} setting {setting}")
        overlap = set(binding["channels"]) & set(binding["settings"])
        require(not overlap, f"{binding['role']} both keys and holds {', '.join(sorted(overlap))}")
    roles = [b["role"] for b in bindings]
    require(len(roles) == len(set(roles)) and plan["camera_role"] in roles,
            "plan bindings must be unique and include the camera")
    return plan


def plan_ticks(plan):
    """Return the native ticks per display frame for a plan."""
    return ticks_per_frame(plan["display_rate"], plan["tick_resolution"])


# --------------------------------------------------------------------------- native addresses
#
# Components write keys to logical addresses on stage roles. The Unreal author maps each
# address to a native track on a possessable binding of the role's actor (or a child
# component binding) in the stage map. Values are written relative to the actor's saved
# rest value in the stage map: the stage at rest is the approved end frame, and every
# treatment is a journey into (or around) it.
#   mode "offset": native value = rest + value      mode "scale": native value = rest * value
#   mode "absolute": native value = value

TRANSFORM = {f"{group}.{axis}": {"track": "transform", "channel": f"{group}.{axis}", "mode": "offset"}
             for group in ("Location", "Rotation") for axis in "XYZ"}
TRANSFORM.update({f"Scale.{axis}": {"track": "transform", "channel": f"Scale.{axis}", "mode": "scale"}
                  for axis in "XYZ"})


def prop(component, name, path, mode):
    return {"track": "float", "component": component, "property": name, "path": path, "mode": mode}


LIGHT = {"intensity": prop("light", "Intensity", "Intensity", "scale")}
NATIVE = {
    "camera": {**TRANSFORM,
               "focal_length": prop("camera", "CurrentFocalLength", "CurrentFocalLength", "scale"),
               "focus_distance": prop("camera", "ManualFocusDistance", "FocusSettings.ManualFocusDistance", "absolute"),
               "aperture": prop("camera", "CurrentAperture", "CurrentAperture", "absolute")},
    "text3d": dict(TRANSFORM),
    "spot_light": {**TRANSFORM, **LIGHT},
    "rect_light": {**TRANSFORM, **LIGHT},
    "directional_light": {**TRANSFORM, **LIGHT},
    "mesh": dict(TRANSFORM),
}
# Glyph groups: one Text3D actor per letter, addressed as g<index>.<channel>
NATIVE["text3d_glyphs"] = {f"g{i:02d}.{name}": spec for i in range(64) for name, spec in TRANSFORM.items()}
SETTINGS = NATIVE  # a take setting is a native channel held at one value for the whole take


def glyph_address(index, channel):
    return f"g{index:02d}.{channel}"


def split_glyph(address):
    member, channel = address.split(".", 1)
    return int(member[1:]), channel


# --------------------------------------------------------------------------- vocabulary


def stage_glyphs(ctx, role):
    spec = ctx.role(role, "text3d_glyphs")
    layout = spec.get("settings", {}).get("glyph_offsets")
    require(isinstance(layout, list) and layout, f"Role {role} needs measured glyph_offsets from the stage receipt")
    return [vector(item, f"{role} glyph offset", 3) for item in layout]


ORDERS = ("left_to_right", "right_to_left", "center_out", "outside_in", "together")


def order_rank(count, order):
    center = (count - 1) / 2
    if order == "left_to_right":
        return list(range(count))
    if order == "right_to_left":
        return list(range(count))[::-1]
    if order in ("center_out", "outside_in"):
        # Dense ranks: one stagger step between successive landing groups.
        distance = [abs(i - center) for i in range(count)]
        if order == "outside_in":
            distance = [max(distance) - d for d in distance]
        levels = sorted(set(distance))
        return [levels.index(d) for d in distance]
    return [0] * count


def camera_axes(rotation):
    """Forward, right and up unit vectors of a rest rotation (roll, pitch, yaw in degrees; roll ignored)."""
    _, pitch, yaw = (math.radians(v) for v in rotation)
    forward = (math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), math.sin(pitch))
    right = (-math.sin(yaw), math.cos(yaw), 0.0)
    up = (-math.sin(pitch) * math.cos(yaw), -math.sin(pitch) * math.sin(yaw), math.cos(pitch))
    return forward, right, up


@component(
    "camera.push",
    "Approach: the camera travels toward its approved framing, arriving on a beat. Distance and the "
    "shape of the travel set the pressure the viewer feels before the arrival.",
    roles=["camera"], qualities={"buildup": "approach", "landing": "camera arrival"},
    params=[
        Param("start", "time", "start", "When the camera starts moving"),
        Param("arrive", "time", "downbeat", "When the camera reaches its approved framing"),
        Param("distance", "number", 900.0, "How far back the camera starts (cm along its view axis)", minimum=0, maximum=20000, unit="cm"),
        Param("rise", "number", 0.0, "Extra height at the start (cm); negative starts lower", minimum=-2000, maximum=2000, unit="cm"),
        Param("drift", "number", 0.0, "Lateral offset at the start (cm); the camera slides to centre", minimum=-2000, maximum=2000, unit="cm"),
        Param("shape", "choice", "in_out", "Travel shape: in_out, out (long tail), in (accelerates into the arrival), linear",
              choices=("in_out", "out", "in", "linear")),
        Param("settle", "int", 0, "Frames of a gentle overshoot and settle after the arrival", minimum=0, maximum=48),
    ])
def camera_push(p, ctx, out):
    require(p["arrive"] > p["start"], "camera.push must arrive after it starts")
    forward, right, up = camera_axes(ctx.role("camera")["rotation"])
    # Start position relative to rest: back along the view axis, raised and slid sideways in camera space.
    offset = [-p["distance"] * f + p["rise"] * u + p["drift"] * r for f, r, u in zip(forward, right, up)]
    settle = max(p["settle"], 2) if p["settle"] else 0
    for axis, travel, along in zip("XYZ", offset, forward):
        if abs(travel) < 1e-9:
            continue
        push = -p["distance"] * along  # the part of this axis's travel that is the push itself
        if settle and abs(push) > 1e-9:
            # Only the push overshoots its arrival; rise and drift simply arrive.
            keys = ease_keys(p["start"], travel, p["arrive"], 0.0, p["shape"])
            keys[-1] = key(p["arrive"], 0.0)
            keys += [key(p["arrive"] + max(1, settle // 3), -push * 0.015), flat(p["arrive"] + settle, 0.0)]
        else:
            keys = ease_keys(p["start"], travel, p["arrive"], 0.0, p["shape"])
        out.animate("camera", f"Location.{axis}", keys)


@component(
    "camera.punch",
    "Impact: on a beat the lens punches in (focal length jumps, then relaxes), giving the hit a physical "
    "jolt without moving the camera's position.",
    roles=["camera"], qualities={"landing": "lens punch"},
    params=[
        Param("at", "time", "downbeat", "The frame of the hit"),
        Param("punch", "number", 0.14, "Extra focal length at the peak, as a fraction of the rest lens", minimum=0, maximum=2),
        Param("decay", "int", 10, "Frames for the lens to relax", minimum=2, maximum=96),
    ])
def camera_punch(p, ctx, out):
    at = p["at"]
    require(at - 1 > ctx.start, "camera.punch needs at least one frame before the hit")
    out.animate("camera", "focal_length", [flat(ctx.start, 1.0), key(at - 1, 1.0, "constant"),
                                           key(at, 1.0 + p["punch"]), flat(at + p["decay"], 1.0)])


@component(
    "camera.rack",
    "Rack focus: the title is held soft in shallow depth of field and resolves into focus on a beat; "
    "an optional slow breathing of focus before the pull adds unease.",
    roles=["camera"], qualities={"buildup": "withheld focus", "landing": "focus pull"},
    params=[
        Param("land", "time", "downbeat", "When focus lands on the title"),
        Param("pull", "int", 6, "Frames the focus pull takes", minimum=1, maximum=96),
        Param("subject_cm", "number", 0.0, "Focus distance of the title (cm); 0 = measured camera-to-title distance at rest", minimum=0, maximum=100000, unit="cm"),
        Param("soft_cm", "number", 220.0, "Focus distance while withheld (cm, in front of the title)", minimum=10, maximum=100000, unit="cm"),
        Param("f_stop", "number", 1.4, "Aperture for the take (smaller = shallower)", minimum=0.7, maximum=32),
        Param("breathe", "number", 0.0, "Fraction the focus drifts toward the title before the pull", minimum=0, maximum=0.9),
    ])
def camera_rack(p, ctx, out):
    land, soft = p["land"], p["soft_cm"]
    sharp = p["subject_cm"] or ctx.setting("camera", "rest_focus_distance", None) or ctx.subject_distance("title")
    start = land - p["pull"]
    require(start > ctx.start, "camera.rack needs room before its landing")
    keys = [flat(ctx.start, soft)]
    if p["breathe"]:
        keys.append(flat(max(ctx.start + 1, start), soft + (sharp - soft) * p["breathe"]))
    elif start > ctx.start + 1:
        keys.append(flat(start, soft))
    keys.append(key(land, sharp))
    keys.append(flat(min(ctx.end_exclusive - 1, land + max(2, p["pull"] // 2)), sharp))
    out.animate("camera", "focus_distance", sorted({k["frame"]: k for k in keys}.values(), key=lambda k: k["frame"]))
    out.set("camera", "aperture", p["f_stop"])


@component(
    "type.converge",
    "Letterforms converge: the letters start widely spaced (and optionally scattered in depth) and snap "
    "into alignment on a beat, in a chosen order, with an overshoot that gives the landing force.",
    roles=["title"], qualities={"buildup": "dispersed letterforms", "landing": "letterform snap"},
    params=[
        Param("land", "time", "downbeat", "When the last letter lands"),
        Param("lead", "int", 30, "Frames each letter travels", minimum=2, maximum=240),
        Param("spread", "number", 2.6, "Starting spacing as a multiple of the final spacing", minimum=1, maximum=12),
        Param("depth", "number", 0.0, "Depth scatter (cm) toward/away from camera at the start", minimum=0, maximum=5000, unit="cm"),
        Param("stagger", "int", 2, "Frames between letters landing", minimum=0, maximum=24),
        Param("order", "choice", "center_out", "Landing order", choices=ORDERS),
        Param("overshoot", "number", 0.06, "How far past alignment a letter travels before settling (fraction)", minimum=0, maximum=0.5),
        Param("settle", "int", 8, "Frames to settle after landing", minimum=2, maximum=48),
        Param("drift", "number", 0.0, "Fraction of the spread the letters slowly close before their lead begins", minimum=0, maximum=0.9),
    ])
def type_converge(p, ctx, out):
    offsets = stage_glyphs(ctx, "title")
    ranks = order_rank(len(offsets), p["order"])
    last = max(ranks)
    for i, offset in enumerate(offsets):
        land = p["land"] - (last - ranks[i]) * p["stagger"]
        far = offset[1] * (p["spread"] - 1)
        depth = 0.0
        if p["depth"]:
            # Deterministic alternating scatter: no randomness, so a take re-compiles identically.
            depth = p["depth"] * (1 if i % 2 else -0.6) * (0.55 + 0.45 * ((i * 7) % 5) / 4)
        start = land - p["lead"]
        require(start >= ctx.start, "type.converge lead starts before the shot; reduce lead or stagger")
        for channel, travel in (("Location.Y", far), ("Location.X", depth)):
            if travel == 0:
                continue
            keys = []
            if p["drift"] and start > ctx.start:
                keys.append(flat(ctx.start, travel))
                travel_at_lead = travel * (1 - p["drift"])
            else:
                travel_at_lead = travel
            keys += snap_keys(land, travel_at_lead, 0.0, p["lead"], p["overshoot"], p["settle"])
            out.animate("title", glyph_address(i, channel), dedupe(keys))


@component(
    "type.rise",
    "Letters rise from below their baseline into place on a beat, one after another, like type being set.",
    roles=["title"], qualities={"landing": "letterform rise"},
    params=[
        Param("land", "time", "downbeat", "When the last letter is set"),
        Param("lead", "int", 10, "Frames each letter travels", minimum=2, maximum=120),
        Param("drop", "number", 60.0, "How far below its baseline a letter starts (cm)", minimum=0, maximum=5000, unit="cm"),
        Param("stagger", "int", 2, "Frames between letters", minimum=0, maximum=24),
        Param("order", "choice", "left_to_right", "Order", choices=ORDERS),
        Param("overshoot", "number", 0.12, "Overshoot fraction", minimum=0, maximum=0.5),
        Param("settle", "int", 6, "Settle frames", minimum=2, maximum=48),
    ])
def type_rise(p, ctx, out):
    offsets = stage_glyphs(ctx, "title")
    ranks = order_rank(len(offsets), p["order"])
    last = max(ranks)
    for i in range(len(offsets)):
        land = p["land"] - (last - ranks[i]) * p["stagger"]
        require(land - p["lead"] >= ctx.start, "type.rise lead starts before the shot")
        out.animate("title", glyph_address(i, "Location.Z"),
                    snap_keys(land, -p["drop"], 0.0, p["lead"], p["overshoot"], p["settle"]))


@component(
    "light.flag_sweep",
    "Concealment: a flag between the key light and the title holds the title in shadow; the shadow "
    "edge creeps, then clears on a beat. The title is present but withheld until the release.",
    roles=["flag"], qualities={"buildup": "concealment", "landing": "shadow release"},
    params=[
        Param("clear", "time", "downbeat", "When the shadow edge has fully cleared the title"),
        Param("release", "int", 4, "Frames the shadow takes to clear", minimum=1, maximum=96),
        Param("travel", "number", 700.0, "How far into the beam the flag starts, from its rest (cm)", minimum=0, maximum=20000, unit="cm"),
        Param("creep", "number", 0.18, "Fraction of the travel crept before the release (a slow tease)", minimum=0, maximum=0.9),
        Param("axis", "choice", "Location.Y", "Direction the flag travels", choices=("Location.Y", "Location.Z", "Location.X")),
        Param("direction", "choice", 1, "Travel sign", choices=(1, -1)),
    ])
def light_flag_sweep(p, ctx, out):
    clear, release = p["clear"], p["release"]
    start = clear - release
    require(start > ctx.start, "light.flag_sweep needs room before the clear")
    # The flag rests out of the key light's path (the approved end frame is lit). The take
    # brings it `travel` cm into the beam, creeps toward rest, and clears to rest on the beat.
    cover = p["travel"] * p["direction"]
    keys = [flat(ctx.start, cover)]
    if p["creep"]:
        keys.append(key(start, cover * (1 - p["creep"]), "cubic", "auto"))
    keys.append(key(clear, 0.0, "cubic", "user"))
    out.animate("flag", p["axis"], dedupe(keys))


@component(
    "light.key_swell",
    "Light reveal: a light rests low, swells or snaps up on a beat. A slow pre-swell reads as "
    "anticipation; a hard switch reads as a hit. Use it on the key to reveal, or on a rim or kicker "
    "to stop edge light giving the shape away early.",
    roles=[], qualities={"buildup": "low key", "landing": "light hit"},
    params=[
        Param("light", "choice", "key", "Which light role to drive", choices=("key", "rim", "fill")),
        Param("at", "time", "downbeat", "When the light reaches full"),
        Param("floor", "number", 0.08, "Level before the reveal, as a fraction of the light's rest intensity", minimum=0, maximum=1),
        Param("pre", "number", 0.25, "Level reached just before the hit (anticipation)", minimum=0, maximum=1),
        Param("ramp", "int", 48, "Frames of the pre-swell", minimum=0, maximum=240),
        Param("snap", "int", 2, "Frames of the final rise", minimum=1, maximum=48),
    ])
def light_key_swell(p, ctx, out):
    ctx.role(p["light"], ("spot_light", "rect_light", "directional_light"))
    at = p["at"]
    keys = [flat(ctx.start, p["floor"])]
    if p["ramp"] and at - p["snap"] - p["ramp"] > ctx.start:
        keys.append(flat(at - p["snap"] - p["ramp"], p["floor"]))
    keys.append(key(at - p["snap"], p["pre"], "cubic", "user"))
    keys.append(key(at, 1.0, "cubic", "user"))
    out.animate(p["light"], "intensity", dedupe(keys))


@component(
    "camera.orbit",
    "Arc: the camera travels on an arc around the title, keeping it centred, and arrives square to the "
    "approved framing on a beat. The changing angle carries the buildup; arriving square is the landing.",
    roles=["camera", "title"], qualities={"buildup": "arc around the subject", "landing": "square arrival"},
    params=[
        Param("start", "time", "start", "When the arc starts"),
        Param("arrive", "time", "downbeat", "When the camera is square to the title"),
        Param("angle", "number", 35.0, "Starting angle around the title (degrees; negative orbits the other way)",
              minimum=-170, maximum=170, unit="deg"),
        Param("shape", "choice", "in_out", "Easing of the arc", choices=("in_out", "out", "in", "linear")),
        Param("samples", "int", 6, "Keys along the arc (more = rounder path, fewer = easier to edit)", minimum=2, maximum=24),
    ])
def camera_orbit(p, ctx, out):
    start, arrive = p["start"], p["arrive"]
    require(arrive > start, "camera.orbit must arrive after it starts")
    cam, centre = ctx.role("camera")["location"], ctx.role("title")["location"]
    dx, dy = cam[0] - centre[0], cam[1] - centre[1]
    radius, base = math.hypot(dx, dy), math.atan2(dy, dx)
    require(radius > 1, "camera.orbit needs the camera away from the title")
    n = min(p["samples"], arrive - start)
    channels = {"Location.X": [], "Location.Y": [], "Rotation.Z": []}
    for i in range(n + 1):
        u = i / n
        frame = round(start + (arrive - start) * u)
        eased = ease_value(u, p["shape"])
        theta = math.radians(p["angle"] * (1 - eased))
        x = centre[0] + radius * math.cos(base + theta) - cam[0]
        y = centre[1] + radius * math.sin(base + theta) - cam[1]
        maker = flat if i in (0, n) else key
        channels["Location.X"].append(maker(frame, x))
        channels["Location.Y"].append(maker(frame, y))
        channels["Rotation.Z"].append(maker(frame, math.degrees(theta)))
    for channel, keys in channels.items():
        out.animate("camera", channel, dedupe(keys))


@component(
    "type.stand",
    "Letters lie flat, face up, and stand into place one after another, the last one on the beat, with a "
    "small overshoot. The word is literally not upright until the landing.",
    roles=["title"], qualities={"buildup": "letterforms laid down", "landing": "letterforms stand up"},
    params=[
        Param("land", "time", "downbeat", "When the last letter is upright"),
        Param("lead", "int", 8, "Frames each letter takes to stand", minimum=2, maximum=120),
        Param("lean", "number", 88.0, "How far each letter starts tipped back (degrees)", minimum=5, maximum=120, unit="deg"),
        Param("stagger", "int", 2, "Frames between letters", minimum=0, maximum=24),
        Param("order", "choice", "left_to_right", "Order", choices=ORDERS),
        Param("overshoot", "number", 0.08, "Overshoot fraction past upright", minimum=0, maximum=0.5),
        Param("settle", "int", 6, "Settle frames", minimum=2, maximum=48),
    ])
def type_stand(p, ctx, out):
    offsets = stage_glyphs(ctx, "title")
    ranks = order_rank(len(offsets), p["order"])
    last = max(ranks)
    for i in range(len(offsets)):
        land = p["land"] - (last - ranks[i]) * p["stagger"]
        require(land - p["lead"] >= ctx.start, "type.stand lead starts before the shot")
        keys = snap_keys(land, -p["lean"], 0.0, p["lead"], p["overshoot"], p["settle"])
        if keys[0]["frame"] > ctx.start:
            keys.insert(0, flat(ctx.start, -p["lean"]))
        out.animate("title", glyph_address(i, "Rotation.Y"), dedupe(keys))


def ease_value(u, shape):
    """Normalised easing used where a path is sampled rather than keyed by Unreal's tangents."""
    if shape == "linear":
        return u
    if shape == "in":
        return u * u * u
    if shape == "out":
        return 1 - (1 - u) ** 3
    return u * u * (3 - 2 * u)


def dedupe(keys):
    """Keep the last key on each frame, in frame order."""
    return sorted({k["frame"]: k for k in keys}.values(), key=lambda k: k["frame"])


# --------------------------------------------------------------------------- stage measurement


def apply_stage_receipt(brief, receipt):
    """Return a copy of the brief whose stage roles carry the measured rest pose.

    The stage receipt (treatment_stage.py) is the authority for rest locations, rotations
    and glyph layout; compiling against it keeps every take relative to the saved map.
    """
    require(receipt.get("schema") == "ue-llm-toolkit.treatment-stage.v1" and receipt.get("status") == "succeeded",
            "A successful treatment stage receipt is required")
    require(receipt.get("launcher_completion") == "verified",
            "The stage receipt was not verified by the launcher (the editor may have failed after writing it)")
    stage_map = (receipt.get("packages") or {}).get("map", {}).get("object_path")
    require(stage_map == brief["stage"]["map"], f"The stage receipt is for {stage_map}, not {brief['stage']['map']}")
    if "stage_spec_sha256" in receipt:
        require(receipt["stage_spec_sha256"] == digest(brief["stage"]),
                "The stage receipt was made from a different stage specification")
    measured = copy.deepcopy(brief)
    for name, role in measured["stage"]["roles"].items():
        rest = receipt["roles"].get(name)
        require(rest is not None, f"The stage receipt has no {name!r} role")
        require(rest["kind"] == role["kind"], f"Stage role {name} changed kind")
        settings = role.setdefault("settings", {})
        if role["kind"] == "text3d_glyphs":
            settings["glyph_offsets"] = rest["glyph_offsets"]
            settings["glyph_labels"] = [m["actor_label"] for m in rest["members"]]
            continue
        role["location"] = [round(v, 4) for v in rest["location"]]
        role["rotation"] = [round(v, 4) for v in rest["rotation"]]
        for field in ("focal_length", "aperture", "focus_distance", "intensity"):
            if field in rest:
                settings[f"rest_{field}"] = round(float(rest[field]), 4)
    validate_brief(measured)
    return measured


# --------------------------------------------------------------------------- divergence


def divergence(plan):
    """Pairwise structural distinctness of treatments in a pass.

    Parallel exploration only pays off when the alternatives differ in idea, not just in
    parameters (Dow et al. 2010; Marks et al. 1997). eMotionGraph's own trial saw agent arms
    converge on variants of one idea. Treatments that use exactly the same components are
    reported as variations; a pass marked divergence 'enforced' refuses them unless their
    origin says 'variation'.
    """
    rows = []
    treatments = plan["treatments"]
    for i, a in enumerate(treatments):
        for b in treatments[i + 1:]:
            ca = {u["use"] for u in a["components"]}
            cb = {u["use"] for u in b["components"]}
            jaccard = len(ca & cb) / len(ca | cb)
            builds_a = {COMPONENTS[c].qualities.get("buildup") for c in ca} - {None}
            builds_b = {COMPONENTS[c].qualities.get("buildup") for c in cb} - {None}
            lands_a = {COMPONENTS[c].qualities.get("landing") for c in ca} - {None}
            lands_b = {COMPONENTS[c].qualities.get("landing") for c in cb} - {None}
            rows.append({"pair": [a["id"], b["id"]], "component_overlap": round(jaccard, 3),
                         "shared_buildup": sorted(builds_a & builds_b), "shared_landing": sorted(lands_a & lands_b),
                         "variation": ca == cb})
    return rows


def enforce_divergence(plan):
    if plan.get("divergence", "enforced") != "enforced":
        return divergence(plan)
    rows = divergence(plan)
    kinds = {t["id"]: t["origin"]["kind"] for t in plan["treatments"]}
    for row in rows:
        a, b = row["pair"]
        if row["variation"] and "variation" not in (kinds[a], kinds[b]):
            raise SpecError(f"Treatments {a} and {b} use the same components: label one a variation, "
                            "change its mechanism, or set divergence 'waived' for this pass")
    return rows
