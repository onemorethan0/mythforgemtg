"""FLUX 3 Image Klein backend: finding it, starting it, its ComfyUI graph and its style LoRAs.

Klein (Black Forest Labs, 5.6B, step-distilled) is Myth Forge's default image model. It differs
from FLUX.1 in every way that matters to this app, which is why it lives in its own module:

  * It needs a RECENT ComfyUI (CLIPLoader type "flux3"). On a machine whose main ComfyUI is
    pinned to an old build, Klein is served by a second instance on :8189. `find()` accepts any
    ComfyUI that really has the model, its encoder and its VAE, so a single modern install works.
  * It is three files (UNET + Qwen3-VL encoder + FLUX.2 VAE), not a checkpoint.
  * FLUX.1 and FLUX.2 LoRAs do NOT fit it. ComfyUI only logs "lora key not loaded" and renders as
    if nothing were there, so a wrong LoRA is a silent no-op. `lora_is_klein()` reads the file's
    own tensor names to tell them apart; the filename is never trusted.
  * Distilled: 16 steps, cfg 1.0. No FluxGuidance node, and the negative prompt is inert.
  * A face is a reference image (ReferenceLatent), not a swap: no ReActor or PuLID is involved.

Every art style works on Klein. Klein follows a written style description closely, so a style
with no Klein LoRA (or one not downloaded yet) runs on its prompt; a LoRA only sharpens it.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

import requests

from comfy_probe import detect_comfy_base, port_open

DEFAULT_MODEL_SPEED = "klein"      # what a new deck / card / sample uses

KLEIN_PORT = 8189
KLEIN_BASE = os.environ.get("MYTHFORGE_KLEIN_COMFY", f"http://127.0.0.1:{KLEIN_PORT}").rstrip("/")

STEPS = 16
CFG = 1.0
SAMPLER = "euler"
SCHEDULER = "simple"
MAX_REFS = 3                       # reference photos of one person per card

FOUND_TTL = 60.0
MISSING_TTL = 10.0
# First load streams ~11 GB of weights through system RAM. Measured on a 32 GB PC: starts from about
# 19 GB free have left 10.6 GB and, at worst, 4.9 GB, so below this a load risks the machine.
MIN_FREE_RAM_GB = float(os.environ.get("MYTHFORGE_KLEIN_MIN_RAM_GB", "18"))


class KleinMemoryError(RuntimeError):
    """Not enough free system RAM to load Klein safely."""


# ── Identification ────────────────────────────────────────────────────────────

def is_klein(name: Optional[str]) -> bool:
    """True for a FLUX 3 Image Klein model file. NOT FLUX.2 Klein, a different architecture."""
    n = (name or "").lower()
    return "klein" in n and re.search(r"flux[ ._-]?3", n) is not None


def wants_klein(model_speed: Optional[str], checkpoint: Optional[str] = None,
                required_type: str = "") -> bool:
    """Should this render go to Klein? An explicit checkpoint always wins, and a style whose LoRA
    was trained on another family (Ragnarok needs SDXL) is never sent to Klein."""
    if checkpoint:
        return is_klein(checkpoint)
    return model_speed == "klein" and not (required_type or "").strip()


# ── Finding a ComfyUI that can run it ─────────────────────────────────────────

_lock = threading.Lock()
_cache: dict = {"at": 0.0, "hit": None, "valid": False}


def _options(base: str, node: str, field: str) -> list:
    """A loader node's choices. ComfyUI has two layouts: [[...choices]] and ["COMBO", {options}]."""
    r = requests.get(f"{base}/object_info/{node}", timeout=5)
    r.raise_for_status()
    spec = (r.json().get(node, {}).get("input", {}).get("required", {}).get(field)) or [[]]
    if isinstance(spec[0], list):
        return spec[0]
    if len(spec) > 1 and isinstance(spec[1], dict):
        return spec[1].get("options") or []
    return []


def _pick(names: list, want, prefer: str = "") -> Optional[str]:
    hits = [n for n in names if not n.startswith("Unconfirmed") and want(n.lower())]
    return next((n for n in hits if prefer and prefer in n.lower()), hits[0] if hits else None)


def probe(base: str) -> Optional[dict]:
    """{"base", "unet", "clip", "vae"} when this ComfyUI can run Klein, else None."""
    try:
        if "flux3" not in _options(base, "CLIPLoader", "type"):
            return None            # too old: it can list the file but not run it
        # The undistilled "base" model needs 50 steps at cfg 3.5; it is for training, not for us.
        unet = _pick(_options(base, "UNETLoader", "unet_name"),
                     lambda n: is_klein(n) and "base" not in n)
        clip = _pick(_options(base, "CLIPLoader", "clip_name"),
                     lambda n: re.search(r"qwen_?3_?vl_4b", n) is not None, prefer="int8")
        vae = _pick(_options(base, "VAELoader", "vae_name"),
                    lambda n: re.search(r"flux[._-]?2.*vae", n) is not None)
    except (OSError, ValueError, AttributeError, IndexError):
        return None
    if not (unet and clip and vae):
        return None
    return {"base": base, "unet": unet, "clip": clip, "vae": vae}


def find(refresh: bool = False) -> Optional[dict]:
    """The running ComfyUI that can serve Klein (its own instance first, then the main one)."""
    now = time.monotonic()
    with _lock:
        ttl = FOUND_TTL if _cache["hit"] else MISSING_TTL
        if not refresh and _cache["valid"] and now - _cache["at"] < ttl:
            return _cache["hit"]
    hit = probe(KLEIN_BASE) if port_open(KLEIN_BASE) else None
    if hit is None:
        main = detect_comfy_base()
        if main != KLEIN_BASE and port_open(main):
            hit = probe(main)
    with _lock:
        _cache.update(at=time.monotonic(), hit=hit, valid=True)
    return hit


def reset() -> None:
    with _lock:
        _cache.update(at=0.0, hit=None, valid=False)


def is_up() -> bool:
    """Is the dedicated Klein instance answering at all?"""
    if not port_open(KLEIN_BASE):
        return False
    try:
        return requests.get(f"{KLEIN_BASE}/system_stats", timeout=2).status_code == 200
    except OSError:
        return False


def free(base: str = KLEIN_BASE) -> None:
    """Ask a ComfyUI to drop its models. Never raises; a stopped server is simply skipped."""
    if not port_open(base):
        return
    try:
        requests.post(f"{base}/free", json={"unload_models": True, "free_memory": True}, timeout=5)
    except OSError:
        pass


# ── Starting it ───────────────────────────────────────────────────────────────

def comfy_root() -> Optional[Path]:
    """The ComfyUI data folder (the one holding models/), from ComfyUI Desktop's own config."""
    cfg = Path(os.environ.get("APPDATA", "")) / "ComfyUI" / "config.json"
    try:
        base = json.loads(cfg.read_text(encoding="utf-8")).get("basePath")
        return Path(base) if base else None
    except (OSError, ValueError, AttributeError):
        return None


def launcher() -> Optional[Path]:
    """The .bat that starts the Klein ComfyUI: MYTHFORGE_KLEIN_LAUNCHER, or ComfyUI-k2\\start_k2.bat
    beside the main install. Returns None when there is none, or when it is not safe to run.

    `--disable-dynamic-vram` is required: without it this ComfyUI generation has blue-screened
    Windows. The script is the single place those flags live, so it is read, never re-typed here."""
    env = os.environ.get("MYTHFORGE_KLEIN_LAUNCHER", "").strip()
    root = comfy_root()
    path = Path(env) if env else (root.parent / "ComfyUI-k2" / "start_k2.bat" if root else None)
    try:
        if path is None or not path.is_file():
            return None
        if "--disable-dynamic-vram" not in path.read_text(encoding="utf-8", errors="replace"):
            print(f"  [klein] {path} lacks --disable-dynamic-vram; refusing to start it.")
            return None
    except OSError:
        return None
    return path


def installed() -> bool:
    """Can Klein be used here? Running now, or startable with the model on disk."""
    if find():
        return True
    root = comfy_root()
    if root is None or launcher() is None:
        return False
    return any(is_klein(f.name) and "base" not in f.name.lower()
               for d in ("diffusion_models", "unet")
               for f in (root / "models" / d).glob("*.safetensors"))


def start(wait_timeout: float = 180.0, emit=lambda msg: None) -> Optional[dict]:
    """Make Klein available, starting its ComfyUI if needed. Returns find()'s dict or None."""
    hit = find(refresh=True)
    if hit:
        return hit
    if is_up():
        emit("⚠ ComfyUI is running but the Klein model, encoder or VAE is missing.")
        return None
    script = launcher()
    if script is None:
        return None
    emit("Starting the FLUX 3 Klein image engine…")
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    try:
        subprocess.Popen(["cmd", "/c", str(script)], cwd=str(script.parent),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=flags)
    except OSError as e:
        emit(f"⚠ Could not start the Klein engine: {e}")
        return None
    deadline = time.monotonic() + wait_timeout
    while time.monotonic() < deadline:
        time.sleep(2)
        if is_up():
            hit = find(refresh=True)
            if hit:
                emit("✓ FLUX 3 Klein is ready.")
                return hit
    emit(f"⚠ The Klein engine did not become ready in {int(wait_timeout)}s.")
    return None


# ── Memory guard ──────────────────────────────────────────────────────────────

def free_ram_gb() -> Optional[float]:
    """Free physical RAM in GB (Windows), or None where it cannot be read."""
    if sys.platform != "win32":
        return None

    class _Mem(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ("total", "avail", "totalpage", "availpage",
                                              "totalvirt", "availvirt", "availext")]
    m = _Mem()
    m.dwLength = ctypes.sizeof(_Mem)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None
    return m.avail / 1024 ** 3


def model_loaded(base: str) -> bool:
    """Does this ComfyUI already hold a model (so a render loads nothing new)?"""
    try:
        devs = requests.get(f"{base}/system_stats", timeout=4).json().get("devices", [])
        return any(d.get("torch_vram_total", 0) > 4 * 1024 ** 3 for d in devs)
    except (OSError, ValueError, AttributeError):
        return False


def check_memory(base: str, wait: float = 30.0) -> None:
    """Raise KleinMemoryError if loading Klein now would leave Windows short of RAM. Waits a
    little first: the LLM that was just unloaded takes a few seconds to give its memory back."""
    if model_loaded(base):
        return
    deadline = time.monotonic() + wait
    while True:
        ram = free_ram_gb()
        if ram is None or ram >= MIN_FREE_RAM_GB:
            return
        if time.monotonic() >= deadline:
            raise KleinMemoryError(
                f"only {ram:.0f} GB of RAM is free and loading FLUX 3 Klein needs about "
                f"{MIN_FREE_RAM_GB:.0f} GB. Close other large programs (a local AI model, a game) "
                f"and try again.")
        time.sleep(3)


# ── LoRA files ────────────────────────────────────────────────────────────────

_KLEIN_KEY = re.compile(r"(?:^|\.|_)(?:content|txt)_mode_blocks[._]")
_family_cache: dict = {}


def lora_dir() -> Optional[Path]:
    root = comfy_root()
    return root / "models" / "loras" if root else None


def _read_keys(path: Path) -> list:
    with path.open("rb") as f:
        size = struct.unpack("<Q", f.read(8))[0]
        if not 2 <= size <= 50_000_000:
            raise ValueError("not a safetensors file")
        return [k for k in json.loads(f.read(size)) if k != "__metadata__"]


def lora_is_klein(filename: str) -> Optional[bool]:
    """Read the LoRA's tensor names: True = fits Klein as this app's ComfyUI loads it, False = made
    for another model, None = the file cannot be read (ComfyUI on another machine, say).

    Diffusers-format Klein LoRAs ("transformer.mode_blocks…to_k") are False on purpose: ComfyUI
    has no mapping for those names, so they load as nothing."""
    folder = lora_dir()
    if folder is None:
        return None
    path = folder / filename
    try:
        stamp = (path.stat().st_mtime_ns, path.stat().st_size)
        key = str(path)
        if key not in _family_cache or _family_cache[key][0] != stamp:
            _family_cache[key] = (stamp, any(_KLEIN_KEY.search(k) for k in _read_keys(path)))
        return _family_cache[key][1]
    except (OSError, ValueError, struct.error):
        return None


def loras_on_disk() -> list[str]:
    folder = lora_dir()
    if folder is None or not folder.is_dir():
        return []
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*.safetensors"))


def match_lora(entry: dict, names: list[str]) -> Optional[str]:
    """The installed file for a style-table entry; a same-named LoRA for another model is skipped."""
    frags = [f.lower() for f in entry["fragments"]]
    return next((n for n in names if any(f in n.lower() for f in frags)
                 and lora_is_klein(n) is not False), None)


# ── Style table ───────────────────────────────────────────────────────────────
# key -> {"loras": [...], "flavors": [...], "mix": bool}
#   loras    the style's standard look on Klein (empty = the prompt alone does it)
#   flavors  optional variations: extra prompt `text` and/or `loras`, picked in the same "flavor"
#            menu as before. Labels match the FLUX.1 ones where those exist, so a saved deck keeps
#            its choice.
#   mix      True = with no flavor chosen, each card draws one at random (the old behaviour of
#            cyberpunk and desert punk). False = no choice means the standard look.
# Strengths are the authors' suggestions, or a cautious 0.8 where none is given.

def _lora(label, fragments, trigger, strength, url, note, dark_only=False) -> dict:
    return {"label": label, "fragments": fragments, "trigger": trigger, "strength": strength,
            "url": url, "note": note, "dark_only": dark_only}


_CIV = "https://civitai.com/models/"
_HF = "https://huggingface.co/"

L_OPULENT = _lora("Opulent Darkness", ["OpulentDarknessFLUXKlein3"], "OpulentDarkness", 0.8,
                  _CIV + "2863183?modelVersionId=3428651",
                  "OpulentDarknessFLUXKlein3.safetensors, 153 MB", dark_only=True)
L_VALLEJO = _lora("Vallejo", ["VALEJO_f3"], "", 0.8, _CIV + "1579164?modelVersionId=3419646",
                  "VALEJO_f3_000002000.safetensors, 153 MB")
L_SORCERY = _lora("Sorcery & Steel", ["Sorcery&SteelFLUXKlein3", "SorcerySteelFLUXKlein3",
                                      "Sorcery_SteelFLUXKlein3"],
                  "Sorcery & Steel", 0.8, _CIV + "2818260?modelVersionId=3422309",
                  "Sorcery&SteelFLUXKlein3.safetensors, 153 MB")
L_WOW = _lora("Warcraft Fanart", ["World of Warcraft Fanart", "World_of_Warcraft_Fanart"], "", 0.8,
              _CIV + "3008014?modelVersionId=3413199",
              "World of Warcraft Fanart.safetensors, 77 MB")
L_80S_FILM = _lora("80s Fantasy Movie", ["80sFantasyMovieFLUXKlein3"],
                   "ArsMovieStill, 80s Fantasy Movie Still", 0.9,
                   _CIV + "789313?modelVersionId=3411299",
                   "80sFantasyMovieFLUXKlein3.safetensors, 153 MB")
L_80S_DARK = _lora("Dark Fantasy 80s", ["DarkFantasy80s_Vivid"], "dfntsy", 0.8,
                   _CIV + "3048035?modelVersionId=3465815",
                   "DarkFantasy80s_Vivid_v1_e3.safetensors, 153 MB")
L_GHIBLI = _lora("Dark Fairytale", ["StudioGhibliDarkFairytaleFLUXKlein3"],
                 "Studio Ghibli Dark Fairytale", 0.9, _CIV + "1349631?modelVersionId=3424366",
                 "StudioGhibliDarkFairytaleFLUXKlein3.safetensors, 153 MB")
L_GITS = _lora("90s Anime Film", ["gits95"], "gits95", 0.9, _CIV + "3034851?modelVersionId=3448290",
               "gits95_000002000.safetensors, 153 MB")
L_PASTEL = _lora("Pastel Anime", ["PastelLora"], "pastelstyle", 0.8,
                 _CIV + "3004857?modelVersionId=3409162", "PastelLora.safetensors, 306 MB")
L_ROCKWELL = _lora("Golden Age (Rockwell)", ["NORMAN_00000"], "", 0.8,
                   _CIV + "2925065?modelVersionId=3419679", "NORMAN_000002000.safetensors, 152 MB")
L_MONET = _lora("Impressionist Oil", ["mnt_oil_klein3"], "mnt_oil", 0.9,
                _HF + "pjecuacion/flux3-klein-mnt-oil-monet-lora", "mnt_oil_klein3.safetensors, 80 MB")
L_HAMMERSHOI = _lora("Quiet Interiors (Hammershøi)", ["Hammershoi_flux3_klein"], "hmrsh style", 1.0,
                     _HF + "jejunepixels/Hammershoi-Flux3-LoRA",
                     "Hammershoi_flux3_klein.safetensors, 161 MB")
L_TINTIN = _lora("Clear-Line Comic", ["tintin-flux3-klein"], "tintin_comic", 0.6,
                 _HF + "SketchyAI/tintin-flux3-klein-LoRA",
                 "tintin-flux3-klein-lora.safetensors, 321 MB")
L_SKETCH = _lora("Construction Sketch", ["Sketchator Klein", "Sketchator_Klein"], "sketchator", 0.8,
                 _CIV + "3070493?modelVersionId=3497278", "Sketchator Klein V1.safetensors, 153 MB")


def _flavor(label, description, text="", loras=(), replaces=False) -> dict:
    """`replaces`: the text stands INSTEAD of the style's own prompt, for a look that contradicts it
    ("classical Renaissance, jewel tones" beat both the Monet and the Hammershoi LoRA, 2026-12-21)."""
    return {"label": label, "description": description, "text": text, "loras": list(loras),
            "replaces": replaces}


# image_gen flips the "character viewed from outside" clause on lands, so a replacing text needs it
_VIEW = ("Third-person view, character viewed from outside. Landscape composition. "
         "Any visible hands have exactly five fingers each.")

STYLES: dict[str, dict] = {
    "mtg_fantasy": {"flavors": [
        _flavor("Opulent Dark", "Dark card-game fantasy with gold filigree and iridescent light.",
                "Opulent dark fantasy, encrusted gold filigree, baroque ornament, iridescent highlights.",
                [L_OPULENT]),
        _flavor("Heroic Game Art", "Chunky armour, bold shapes and saturated magic, like classic MMO art.",
                "Heroic fantasy game art, oversized ornate armour, bold shapes, saturated magical glow.",
                [L_WOW]),
        _flavor("Sorcery & Steel", "Raw heavy-metal fantasy, like 80s and 90s tabletop covers.",
                "Raw heavy metal fantasy character art, inked shadows, airbrushed colour.", [L_SORCERY]),
    ]},
    "cyberpunk": {"mix": True, "flavors": [
        _flavor("Neon CG", "High-saturation neon CG: chrome, holograms, futuristic city tech.",
                "Polished high-saturation cyberpunk CG, chrome surfaces, floating holograms."),
        _flavor("Cinematic City", "Film-still megacity with depth, haze and practical neon.",
                "Cinematic film still of a dense megacity, layered depth, light haze, practical neon signs."),
        _flavor("Blade Runner '82", "Rainy analogue noir with smoke and searchlights.",
                "Analogue 1982 science fiction film look, rain, smoke, shafts of searchlight, film grain."),
        _flavor("Retro-Futurism", "Clean 1970s-80s industrial design illustration.",
                "Retro-futurist gouache concept art of the late 1970s, sleek industrial design, clean light."),
        _flavor("Neon Abyss", "Deep shadow with intense glowing accents.",
                "Deep atmospheric shadow broken by intense glowing accents, the subject clearly lit."),
        _flavor("90s Anime Film", "Hand-painted cel animation in the manner of 90s cyberpunk films.",
                "1990s hand-painted cel animation film frame, muted palette, detailed machinery.", [L_GITS]),
    ]},
    "desert_punk": {"mix": True, "flavors": [
        _flavor("Retro Dystopia", "Weathered retro-future dystopia: salvaged tech, rust, grime.",
                "Weathered retro-future dystopia, salvaged technology, rust and grime."),
        _flavor("Mad Max", "High-contrast desert action with dust and machines.",
                "High-contrast desert action film still, dust plumes, brutal improvised vehicles."),
        _flavor("Wasteland", "Bleak painted concept art of empty ruins.",
                "Bleak painted wasteland concept art, vast empty ruins, bleached light."),
    ]},
    "anime_soft": {"loras": [L_PASTEL]},
    "gothic_horror": {"loras": [L_OPULENT]},
    "watercolor": {"flavors": [
        _flavor("Dark Fairytale", "Moody storybook watercolour with inked shapes.",
                "Moody fairytale watercolour, inked outlines, moonlit forest greens and blues.", [L_GHIBLI]),
    ]},
    "oil_painting": {"flavors": [
        _flavor("Impressionist", "Broken brushstrokes, hazy light, soft colour.",
                "Impressionist oil painting. Short broken brushstrokes of pure colour, soft edges, hazy "
                "outdoor light, pale violet shadows, forms dissolving into dabs of paint. " + _VIEW,
                [L_MONET], replaces=True),
        _flavor("Quiet Interiors", "Muted, still and sparse, in the Hammershøi manner.",
                "Quiet oil painting in muted greys, off-white and pale brown. Sparse, still scene with "
                "large empty areas, soft diffuse daylight, thin feathery brushwork. " + _VIEW,
                [L_HAMMERSHOI], replaces=True),
    ]},
    # New styles (their prompt text lives with the other presets in image_gen._LORA_PRESETS).
    "heroic_paperback":  {"loras": [L_VALLEJO]},
    "fantasy_film_80s":  {"loras": [L_80S_FILM], "flavors": [
        _flavor("Darker Film", "Matte-painted castles, theatrical fog, torchlight.",
                "Matte-painting castles, theatrical fog, torch-lit depth.", [L_80S_DARK]),
    ]},
    "dark_fairytale":    {"loras": [L_GHIBLI]},
    "golden_age":        {"loras": [L_ROCKWELL]},
    "clear_line_comic":  {"loras": [L_TINTIN]},
    "ink_sketch":        {"loras": [L_SKETCH]},
}


def style(key: str) -> dict:
    s = STYLES.get(key, {})
    return {"loras": s.get("loras", []), "flavors": s.get("flavors", []), "mix": bool(s.get("mix"))}


def _stack(label: str, text: str, loras: list, names: list[str], replaces: bool = False) -> dict:
    hit = [(e, match_lora(e, names)) for e in loras]
    resolved = [{"label": e["label"], "filename": f, "trigger": e["trigger"],
                 "model_strength": e["strength"], "clip_strength": 0.0,
                 "dark_only": e["dark_only"]} for e, f in hit if f]
    triggers = ", ".join(e["trigger"] for e in resolved if e["trigger"])
    return {"label": label, "loras": resolved, "style_text": f"{text} " if text else "", "replaces": replaces,
            "trigger_prefix": f"{triggers}. " if triggers else ""}


def resolve_stacks(key: str, names: list[str], flavor: str = "") -> list[dict]:
    """The prompt/LoRA stacks a deck in this style draws from: one entry, or several for a mix.
    Never empty: with no LoRA installed a stack is just its prompt text."""
    spec = style(key)
    flavors = {f["label"].lower(): f for f in spec["flavors"]}
    pick = (flavor or "").strip().lower()
    if pick in flavors:
        f = flavors[pick]
        return [_stack(f["label"], f["text"], f["loras"], names, f["replaces"])]
    if spec["mix"]:
        return [_stack(f["label"], f["text"], f["loras"], names, f["replaces"]) for f in spec["flavors"]]
    return [_stack("Standard", "", spec["loras"], names)]


def describe_style(key: str, names: list[str]) -> dict:
    """What the style picker shows when Klein is the model. Same shape as the FLUX.1 fields."""
    spec = style(key)

    def rows(loras):
        return [{"label": e["label"], "installed": match_lora(e, names) is not None,
                 "download_url": e["url"], "download_note": e["note"]} for e in loras]
    loras = rows(spec["loras"])
    variants = []
    for f in spec["flavors"]:
        fl = rows(f["loras"])
        variants.append({"label": f["label"], "description": f["description"], "ready": True,
                         "partial": False, "loras": fl,
                         "missing": [r["label"] for r in fl if not r["installed"]]})
    return {"loras": loras, "variants": variants, "mix": spec["mix"],
            "enhanced": bool(loras) and all(r["installed"] for r in loras)}


# ── The ComfyUI graph ─────────────────────────────────────────────────────────

def build_workflow(assets: dict, positive: str, seed: int, *, width: int, height: int,
                   steps: Optional[int] = None, cfg: Optional[float] = None,
                   sampler: Optional[str] = None, scheduler: Optional[str] = None,
                   loras: Optional[list] = None, references: Optional[list] = None) -> dict:
    """Klein text-to-image, with optional style LoRAs and optional reference photos of a person."""
    wf: dict = {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": assets["unet"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": assets["clip"], "type": "flux3", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": assets["vae"]}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"text": positive, "clip": ["2", 0]}},
        "5": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptyFlux2LatentImage",
              "inputs": {"width": width, "height": height, "batch_size": 1}},
    }
    model, cond, nid = ["1", 0], ["4", 0], 20
    for e in loras or []:
        wf[str(nid)] = {"class_type": "LoraLoaderModelOnly",
                        "inputs": {"model": model, "lora_name": e["filename"],
                                   "strength_model": e["model_strength"]}}
        model, nid = [str(nid), 0], nid + 1
    for name in (references or [])[:MAX_REFS]:
        load, scale, enc, ref = (str(nid + i) for i in range(4))
        wf[load] = {"class_type": "LoadImage", "inputs": {"image": name}}
        wf[scale] = {"class_type": "ImageScaleToTotalPixels",
                     "inputs": {"image": [load, 0], "upscale_method": "lanczos",
                                "megapixels": 1.0, "resolution_steps": 16}}
        wf[enc] = {"class_type": "VAEEncode", "inputs": {"pixels": [scale, 0], "vae": ["3", 0]}}
        wf[ref] = {"class_type": "ReferenceLatent",
                   "inputs": {"conditioning": cond, "latent": [enc, 0]}}
        cond, nid = [ref, 0], nid + 4
    wf["7"] = {"class_type": "KSampler",
               "inputs": {"seed": seed, "steps": steps or STEPS, "cfg": cfg or CFG,
                          "sampler_name": sampler or SAMPLER, "scheduler": scheduler or SCHEDULER,
                          "denoise": 1.0, "model": model, "positive": cond, "negative": ["5", 0],
                          "latent_image": ["6", 0]}}
    wf["8"] = {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}}
    wf["9"] = {"class_type": "SaveImage",
               "inputs": {"filename_prefix": "mtg_card", "images": ["8", 0]}}
    return wf
