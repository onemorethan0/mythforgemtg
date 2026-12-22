// ── Generation settings schema ────────────────────────────────────────────────
// SINGLE SOURCE OF TRUTH for the per-step "Advanced" configuration panels.
// Each descriptor drives both the UI (rendered by ConfigField) and the payload
// sent to the backend. Keys MUST match server.py GenSettingsModel / image_gen
// GenSettings field names. Adding a new knob = add one entry here.
//
// field: {
//   key, panel, type ('slider'|'number'|'select'|'toggle'|'lora'),
//   label, default, help?,
//   min?, max?, step?,            // slider/number — `step` is the numeric increment
//   options?: [{value,label}],    // select
//   showIf?: (values) => boolean, // conditional visibility
// }
//
// `panel` (which wizard step owns the field) is deliberately NOT called `step`:
// sliders also need a numeric `step` increment for <input type="range">, and a
// single object literal cannot hold both. It used to try — `{ panel: 'theme', …,
// step: 0.1 }` — and the later key silently won, so `f.step` came back 0.1 and
// `stepFields('theme')` never matched. That hid the only three sliders in the
// whole schema (FLUX guidance, Sampler steps, Face identity strength) from the
// Advanced panels entirely, and made ConfigField's slider branch dead code.

export const GEN_SETTINGS_SCHEMA = [
  // ── Theme step (image generation) ──────────────────────────────────────────
  {
    key: 'guidance', panel: 'theme', type: 'slider',
    label: 'Guidance', min: 1.5, max: 5, step: 0.1, default: 3.5,
    help: 'Higher = stronger prompt adherence but less variety. 3.5 is the FLUX-dev sweet spot; lower (≈2.5) loosens compositions. Leave it alone on FLUX 3 Klein: any other value doubles the render time.',
  },
  {
    key: 'steps', panel: 'theme', type: 'slider',
    label: 'Sampler steps', min: 8, max: 40, step: 1, default: 28,
    help: 'More steps = more detail but slower. 28 is the quality/speed default for flux-dev (near-identical to 35, ~20% faster); raise toward 35 for max fidelity. Left at 28, FLUX 3 Klein uses its own 16.',
  },
  {
    key: 'seed_mode', panel: 'theme', type: 'select',
    label: 'Seed', default: 'random',
    options: [
      { value: 'random', label: 'Random (varied per card)' },
      { value: 'fixed',  label: 'Fixed (reproducible)' },
    ],
    help: 'Fixed reuses one seed so a re-run reproduces the same image.',
  },
  {
    key: 'seed', panel: 'theme', type: 'number',
    label: 'Seed value', default: 0, min: 0, max: 4294967295,
    showIf: v => v.seed_mode === 'fixed',
  },
  {
    key: 'lora_overrides', panel: 'theme', type: 'lora',
    label: 'LoRAs', default: null,
    help: 'Override the art-style default: pick which installed LoRAs to apply and their strength. Leave unchanged to use the style preset.',
  },
  {
    key: 'safe_mode', panel: 'theme', type: 'toggle',
    label: 'Safe mode (stability)', default: false,
    help: 'Lowers steps + resolution to reduce peak GPU/CPU load — use if generation has crashed/rebooted your machine.',
  },
  // enhance + face_fix are surfaced as a prominent "Image Quality" block in
  // StepTheme (not buried in Advanced), so they're marked hidden here — they stay
  // in DEFAULTS + the payload, just not rendered inside the Advanced panel.
  {
    key: 'enhance', panel: 'theme', type: 'toggle', hidden: true,
    label: 'Enhanced coherence (PAG)', default: false,
    help: 'Perturbed-Attention Guidance — improves anatomy, faces, and overall structure (fewer malformed or abstract subjects). Roughly doubles render time. Great for character-heavy decks; especially helps the Ragnarok/anime styles.',
  },
  {
    key: 'face_fix', panel: 'theme', type: 'toggle', hidden: true,
    label: 'Face fix (FaceDetailer)', default: false,
    help: 'Detects faces and re-renders them at higher detail (Impact Pack). Fixes small, blurry, or malformed faces on character cards. SDXL / Illustrious only (incl. Ragnarok). Adds a short pass per detected face.',
  },
  // style_variant pins a preset's rotation flavor (e.g. cyberpunk "Blade Runner '82")
  // deck-wide. '' = Variety mix (per-card rotation, the default). Surfaced by a
  // contextual "flavor" selector in StepTheme next to the art-style grid (only for
  // presets that expose variants), so it's hidden from the Advanced panel here.
  {
    key: 'style_variant', panel: 'theme', type: 'select', hidden: true,
    label: 'Style variant', default: '',
  },

  // ── Face step ────────────────────────────────────────────────────────────────
  {
    key: 'face_method', panel: 'face', type: 'select',
    label: 'Face method', default: 'auto',
    options: [
      { value: 'auto',       label: 'Auto (best available)' },
      { value: 'reactor',    label: 'ReActor (face swap)' },
      { value: 'pulid_flux', label: 'PuLID (FLUX identity)' },
      { value: 'none',       label: 'None (no face)' },
    ],
    help: 'How the reference photo is applied to generated characters.',
  },
  {
    key: 'face_weight', panel: 'face', type: 'slider',
    label: 'Face identity strength', min: 0.5, max: 1.0, step: 0.05, default: 0.75,
    help: 'PuLID identity weight. Higher = closer to the reference face but more rigid composition.',
    showIf: v => v.face_method === 'pulid_flux' || v.face_method === 'auto',
  },
]

// Default value map derived from the schema.
export const DEFAULTS = Object.fromEntries(
  GEN_SETTINGS_SCHEMA.map(f => [f.key, f.default])
)

// All fields belonging to a given step.
export const stepFields = step => GEN_SETTINGS_SCHEMA.filter(f => f.panel === step)

// Which steps actually have configurable fields (so steps without any don't render an empty panel).
export const STEPS_WITH_FIELDS = [...new Set(GEN_SETTINGS_SCHEMA.map(f => f.panel))]

// Build the backend `gen_settings` payload, omitting "auto"/default sentinels that
// mean "let the backend decide" so we don't override server defaults needlessly.
export function toGenSettingsPayload(values) {
  const out = {}
  for (const f of GEN_SETTINGS_SCHEMA) {
    const v = values[f.key]
    if (v === undefined || v === null) continue
    if (f.key === 'face_method' && v === 'auto') continue          // auto → backend auto-detect
    // Left at its default means "let each model use its own": 28 steps is right for FLUX dev, but
    // Klein wants 16, Turbo 8 and Schnell 8. Sending 28 made Turbo and Fast as slow as Quality.
    if ((f.key === 'steps' || f.key === 'guidance') && v === f.default) continue
    if (f.key === 'seed') { if (values.seed_mode === 'fixed') out.seed = Number(v); continue }
    if (f.key === 'lora_overrides') {
      if (Array.isArray(v) && v.length) out.lora_overrides = v
      continue
    }
    if (f.key === 'style_variant') { if (v) out.style_variant = v; continue }  // '' = Variety mix → omit
    out[f.key] = v
  }
  return out
}
