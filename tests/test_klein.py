"""FLUX 3 Klein: detection, routing, LoRA-family checks, style stacks, the graph, and the guards
that keep the app from killing or overloading the shared Klein ComfyUI. Offline: no HTTP."""
from __future__ import annotations

import json
import struct

import pytest

import image_gen as ig
import klein
import services

ASSETS = {"base": "http://127.0.0.1:8189", "unet": "flux3-image-klein-int8-convrot.safetensors",
          "clip": "qwen3vl_4b_int8_convrot.safetensors", "vae": "flux2-vae.safetensors"}


@pytest.fixture(autouse=True)
def _fresh():
    klein.reset()
    yield
    klein.reset()


def _write_lora(path, keys):
    head = json.dumps({k: {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]} for k in keys}).encode()
    path.write_bytes(struct.pack("<Q", len(head)) + head + b"\0\0")


# -- identification and routing --------------------------------------------------------------------

@pytest.mark.parametrize("name,expected", [
    ("flux3-image-klein-int8-convrot.safetensors", True),
    ("FLUX-3-Image-Klein-Q8_0.gguf", True),
    ("flux.3_klein.safetensors", True),
    ("flux-2-klein-9b.safetensors", False),      # a different architecture
    ("flux1-dev-fp8.safetensors", False),
    (None, False),
])
def test_is_klein(name, expected):
    assert klein.is_klein(name) is expected


def test_klein_is_not_flux1():
    assert not ig._is_flux(ASSETS["unet"]) and ig._is_flux("flux-2-klein-9b.safetensors")


@pytest.mark.parametrize("speed,ckpt,required,expected", [
    ("klein", None, "", True),
    ("klein", "", "", True),
    ("quality", None, "", False),
    ("klein", None, "sdxl", False),                       # Ragnarok's LoRA is SDXL
    ("klein", "illustriousXL.safetensors", "", False),    # a pinned checkpoint wins
    ("quality", ASSETS["unet"], "", True),
])
def test_wants_klein(speed, ckpt, required, expected):
    assert klein.wants_klein(speed, ckpt, required) is expected


# -- finding a ComfyUI that can run it -------------------------------------------------------------

def _server(monkeypatch, types=("flux", "flux3"), unets=(ASSETS["unet"],),
            clips=("qwen3vl_8b_int8_convrot.safetensors", "qwen3vl_4b_fp8_scaled.safetensors", ASSETS["clip"])):
    table = {("CLIPLoader", "type"): list(types), ("UNETLoader", "unet_name"): list(unets),
             ("CLIPLoader", "clip_name"): list(clips),
             ("VAELoader", "vae_name"): ["ae.safetensors", ASSETS["vae"]]}
    monkeypatch.setattr(klein, "_options", lambda base, node, field: table[(node, field)])


def test_probe_picks_the_matching_files(monkeypatch):
    _server(monkeypatch)
    assert klein.probe(ASSETS["base"]) == ASSETS


def test_an_old_comfyui_that_only_lists_the_file_is_rejected(monkeypatch):
    _server(monkeypatch, types=("flux", "flux2"))
    assert klein.probe("http://x") is None


def test_the_undistilled_base_model_is_not_used(monkeypatch):
    _server(monkeypatch, unets=("flux3-image-klein-base-bf16.safetensors",))
    assert klein.probe("http://x") is None


@pytest.mark.parametrize("spec", [[["a", "b"]], ["COMBO", {"options": ["a", "b"]}]])
def test_both_object_info_layouts_are_read(monkeypatch, spec):
    class R:
        def raise_for_status(self): pass
        def json(self): return {"N": {"input": {"required": {"f": spec}}}}
    monkeypatch.setattr(klein.requests, "get", lambda *a, **k: R())
    assert klein._options("http://x", "N", "f") == ["a", "b"]


# -- LoRA files ------------------------------------------------------------------------------------

def test_lora_family_comes_from_the_tensors_not_the_name(monkeypatch, tmp_path):
    monkeypatch.setattr(klein, "lora_dir", lambda: tmp_path)
    _write_lora(tmp_path / "good.safetensors", ["diffusion_model.content_mode_blocks.image.0.q_proj.lora_A.weight"])
    _write_lora(tmp_path / "klein3_fake.safetensors", ["lora_unet_double_blocks_0_img_attn_proj.lora_up.weight"])
    # Diffusers names: a real Klein LoRA that ComfyUI has no mapping for, so it would do nothing.
    _write_lora(tmp_path / "diffusers.safetensors", ["transformer.mode_blocks.image.0.attn.to_k.lora_A.weight"])
    (tmp_path / "junk.safetensors").write_bytes(b"<!doctype html>")
    assert klein.lora_is_klein("good.safetensors") is True
    assert klein.lora_is_klein("klein3_fake.safetensors") is False
    assert klein.lora_is_klein("diffusers.safetensors") is False
    assert klein.lora_is_klein("junk.safetensors") is None
    assert klein.lora_is_klein("absent.safetensors") is None


def test_a_wrong_family_file_never_fills_a_style_slot(monkeypatch):
    monkeypatch.setattr(klein, "lora_is_klein", lambda n: n.startswith("ok"))
    entry = {"fragments": ["pastel"]}
    assert klein.match_lora(entry, ["flux1_pastel.safetensors", "ok_pastel.safetensors"]) == "ok_pastel.safetensors"
    assert klein.match_lora(entry, ["flux1_pastel.safetensors"]) is None


# -- styles ----------------------------------------------------------------------------------------

def test_every_klein_style_is_a_real_preset():
    assert set(klein.STYLES) <= set(ig._LORA_PRESETS)


def test_flavors_keep_the_names_saved_decks_use():
    for key in ("cyberpunk", "desert_punk"):
        old = {s["label"] for s in ig._LORA_PRESETS[key]["lora_rotation"]}
        assert old <= {f["label"] for f in klein.style(key)["flavors"]}


@pytest.mark.parametrize("key", sorted(ig._LORA_PRESETS))
def test_every_style_renders_with_no_lora_installed(key):
    stacks = klein.resolve_stacks(key, [])
    assert stacks and all(s["loras"] == [] and s["trigger_prefix"] == "" for s in stacks)


def test_mix_draws_from_all_flavors_and_a_pin_picks_one():
    assert len(klein.resolve_stacks("cyberpunk", [])) == 6
    assert [s["label"] for s in klein.resolve_stacks("cyberpunk", [], "neon abyss")] == ["Neon Abyss"]
    assert [s["label"] for s in klein.resolve_stacks("mtg_fantasy", [])] == ["Standard"]
    assert [s["label"] for s in klein.resolve_stacks("mtg_fantasy", [], "Gone")] == ["Standard"]


def test_an_installed_lora_brings_its_trigger():
    f = "OpulentDarknessFLUXKlein3.safetensors"
    s = klein.resolve_stacks("gothic_horror", [f])[0]
    assert s["loras"][0]["filename"] == f and s["trigger_prefix"] == "OpulentDarkness. "


def test_picker_reports_what_is_installed():
    d = klein.describe_style("oil_painting", ["mnt_oil_klein3.safetensors"])
    assert {v["label"]: v["missing"] for v in d["variants"]} == {
        "Impressionist": [], "Quiet Interiors": ["Quiet Interiors (Hammershøi)"]}


# -- the graph -------------------------------------------------------------------------------------

def _nodes(wf, cls):
    return [n for n in wf.values() if n["class_type"] == cls]


def test_plain_graph_uses_the_distilled_settings():
    wf = klein.build_workflow(ASSETS, "a dragon", 5, width=1152, height=768)
    ks = _nodes(wf, "KSampler")[0]["inputs"]
    assert (ks["steps"], ks["cfg"], ks["model"], ks["positive"]) == (16, 1.0, ["1", 0], ["4", 0])
    assert _nodes(wf, "CLIPLoader")[0]["inputs"]["type"] == "flux3"


def test_loras_and_references_chain_and_every_link_exists():
    loras = [{"filename": "a", "model_strength": 0.8}, {"filename": "b", "model_strength": 0.5}]
    wf = klein.build_workflow(ASSETS, "x", 1, width=1152, height=768, loras=loras,
                              references=["1.png", "2.png", "3.png", "4.png"])
    assert len(_nodes(wf, "LoraLoaderModelOnly")) == 2
    assert len(_nodes(wf, "ReferenceLatent")) == klein.MAX_REFS
    for n in wf.values():
        for v in n["inputs"].values():
            if isinstance(v, list):
                assert v[0] in wf
    ks = _nodes(wf, "KSampler")[0]["inputs"]
    assert wf[ks["model"][0]]["inputs"]["lora_name"] == "b"
    assert wf[ks["positive"][0]]["class_type"] == "ReferenceLatent"


# -- ImageGen on Klein -----------------------------------------------------------------------------

@pytest.fixture
def make_gen(monkeypatch):
    monkeypatch.setattr(klein, "find", lambda refresh=False: dict(ASSETS))
    monkeypatch.setattr(klein, "check_memory", lambda base, wait=30.0: None)
    monkeypatch.setattr(klein, "_options", lambda *a: ["OpulentDarknessFLUXKlein3.safetensors", "df_style_v1.1.safetensors"])
    monkeypatch.setattr(klein, "lora_is_klein", lambda n: "Klein3" in n)
    monkeypatch.setattr(ig.ImageGen, "_check_server", lambda self: True)

    def make(settings=None, **kw):
        return ig.ImageGen(model_speed="klein", gen_settings=ig.GenSettings.from_dict(settings), **kw)
    return make


def _render(gen, monkeypatch, tmp_path, **kw):
    sent = []
    monkeypatch.setattr(gen, "_queue_prompt", lambda wf: sent.append(wf) or "id")
    monkeypatch.setattr(gen, "_wait_for_image", lambda pid, cancel_event=None: None)
    gen.generate("a lich on a throne", str(tmp_path / "x"), **kw)
    return sent[0]


def test_imagegen_routes_to_the_klein_server(make_gen):
    g = make_gen()
    assert g.comfy_base == ASSETS["base"] and g.checkpoint == ASSETS["unet"]
    assert g.face_method == "klein_ref" and g.face_method_label == "FLUX 3 Klein reference photo"


def test_saved_flux1_slider_defaults_do_not_reach_klein(make_gen, monkeypatch, tmp_path):
    wf = _render(make_gen({"steps": 28, "guidance": 3.5}), monkeypatch, tmp_path)
    ks = _nodes(wf, "KSampler")[0]["inputs"]
    assert (ks["steps"], ks["cfg"]) == (16, 1.0)


def test_dark_lora_follows_the_theme(make_gen, monkeypatch, tmp_path):
    g = make_gen(art_style="gothic_horror")
    g.theme_darkness = 0.5
    wf = _render(g, monkeypatch, tmp_path)
    assert _nodes(wf, "LoraLoaderModelOnly")[0]["inputs"]["strength_model"] == 0.4


def test_flavor_text_and_style_prompt_both_reach_the_model(make_gen, monkeypatch, tmp_path):
    wf = _render(make_gen({"style_variant": "Neon Abyss"}, art_style="cyberpunk"), monkeypatch, tmp_path)
    text = _nodes(wf, "CLIPTextEncode")[0]["inputs"]["text"]
    assert "cyberpunk concept art" in text and "intense glowing accents" in text and "a lich on a throne" in text


def test_a_replacing_flavor_drops_the_prompt_it_contradicts(make_gen, monkeypatch, tmp_path):
    """"Classical Renaissance, jewel tones" in front of the Monet LoRA gave an Old Master."""
    for flavor, word in (("Impressionist", "broken brushstrokes"), ("Quiet Interiors", "muted greys")):
        wf = _render(make_gen({"style_variant": flavor}, art_style="oil_painting"), monkeypatch, tmp_path)
        text = _nodes(wf, "CLIPTextEncode")[0]["inputs"]["text"]
        assert word in text and "a lich on a throne" in text and "Renaissance" not in text
        assert "character viewed from outside" in text        # the clause lands flip
    wf = _render(make_gen(art_style="oil_painting"), monkeypatch, tmp_path)
    assert "Renaissance" in _nodes(wf, "CLIPTextEncode")[0]["inputs"]["text"]


def test_a_face_becomes_a_reference_image(make_gen, monkeypatch, tmp_path):
    wf = _render(make_gen(), monkeypatch, tmp_path, face_comfy_name="me.png", face_comfy_names=["me.png", "me2.png"])
    assert [n["inputs"]["image"] for n in _nodes(wf, "LoadImage")] == ["me.png", "me2.png"]
    assert "reference photo" in _nodes(wf, "CLIPTextEncode")[0]["inputs"]["text"]


def test_flux1_loras_chosen_by_hand_are_skipped(make_gen):
    g = make_gen({"lora_overrides": [{"filename": "df_style_v1.1.safetensors"},
                                     {"filename": "OpulentDarknessFLUXKlein3.safetensors", "model_strength": 0.6}]})
    assert [e["filename"] for e in g.active_loras] == ["OpulentDarknessFLUXKlein3.safetensors"]


def test_a_custom_style_is_not_replaced_by_mtg_fantasy(make_gen, monkeypatch):
    mine = {"label": "Mine", "flux_prefix": "My look. ", "loras": []}
    monkeypatch.setattr(ig, "_load_custom_presets", lambda: {"mine": mine})
    g = make_gen(art_style="mine")
    assert g.art_style == "mine" and g.active_flux_prefix == "My look. "


def test_without_klein_it_falls_back_to_flux_dev(make_gen, monkeypatch):
    monkeypatch.setattr(klein, "find", lambda refresh=False: None)
    monkeypatch.setattr(ig, "_detect_comfy_base", lambda: "http://127.0.0.1:8188")
    monkeypatch.setattr(ig.ImageGen, "_detect_checkpoint", lambda self: "flux1-dev-fp8.safetensors")
    monkeypatch.setattr(ig.ImageGen, "_get_available_nodes", lambda self: set())
    monkeypatch.setattr(ig.ImageGen, "_query_model_list", lambda self, *a: [])
    g = make_gen()
    assert g._klein is None and g.model_speed == "quality" and g.checkpoint == "flux1-dev-fp8.safetensors"


def test_cancel_only_touches_our_own_job(make_gen, monkeypatch):
    import threading
    posts = []
    monkeypatch.setattr(ig.requests, "post", lambda url, json=None, timeout=0: posts.append((url.rsplit("/", 1)[1], json)))
    ev = threading.Event()
    ev.set()
    assert make_gen()._wait_for_image("mine", cancel_event=ev) is None
    assert posts == [("queue", {"delete": ["mine"]}), ("interrupt", {"prompt_id": "mine"})]


# -- guards ----------------------------------------------------------------------------------------

def test_low_memory_refuses_to_load_with_a_plain_reason(monkeypatch):
    monkeypatch.setattr(klein, "model_loaded", lambda base: False)
    monkeypatch.setattr(klein, "free_ram_gb", lambda: 7.2)
    with pytest.raises(klein.KleinMemoryError, match="7 GB of RAM is free"):
        klein.check_memory("http://x", wait=0)
    monkeypatch.setattr(klein, "model_loaded", lambda base: True)
    klein.check_memory("http://x", wait=0)          # already loaded: nothing new to fit


def test_the_repair_step_never_touches_the_klein_comfyui(monkeypatch):
    k2 = (11, r"python.exe C:\x\ComfyUI-k2\main.py --port 8189 --disable-dynamic-vram")
    monkeypatch.setattr(services, "_list_comfyui_processes", lambda: [k2])
    assert services._comfyui_running_without_offload_fix() is False
    monkeypatch.setattr(services, "_list_comfyui_processes", lambda: [k2, (12, r"python ComfyUI\main.py --port 8188")])
    assert services._comfyui_running_without_offload_fix() is True
    killed = []
    monkeypatch.setattr(services.subprocess, "run", lambda cmd, **k: killed.append(cmd))
    monkeypatch.setattr(services.time, "sleep", lambda s: None)
    services._kill_comfyui_processes()
    assert [c[-1] for c in killed] == ["12"]


@pytest.mark.parametrize("flags,ok", [("--disable-dynamic-vram --highvram", True), ("--highvram", False)])
def test_the_launcher_must_carry_the_safety_flag(monkeypatch, tmp_path, flags, ok):
    bat = tmp_path / "start.bat"
    bat.write_text(f"python main.py --port 8189 {flags}")
    monkeypatch.setenv("MYTHFORGE_KLEIN_LAUNCHER", str(bat))
    assert (klein.launcher() == bat) is ok


def test_backend_choice_and_fallback(monkeypatch):
    calls = []
    monkeypatch.setattr(services, "_ensure_comfyui_ready", lambda *a, **k: calls.append("main") or True)
    monkeypatch.setattr(services, "_check_service", lambda *a, **k: True)
    monkeypatch.setattr(ig.ImageGen, "health_check", staticmethod(lambda *a: {"ok": True, "base_url": "main"}))
    monkeypatch.setattr(klein, "free", lambda base=klein.KLEIN_BASE: calls.append(f"free {base[-4:]}"))
    monkeypatch.setattr(klein, "start", lambda **k: dict(ASSETS))
    assert services._ensure_art_backend(model_speed="klein")["base_url"] == ASSETS["base"]
    assert calls == ["free 8188"]
    calls.clear()
    services._ensure_art_backend(model_speed="klein", art_style="ragnarok_online")
    monkeypatch.setattr(klein, "start", lambda **k: None)
    services._ensure_art_backend(model_speed="klein")
    assert calls == ["main", "main"]
