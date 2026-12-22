// Which image model a render uses, and what an art style looks like on it.
//
// FLUX 3 Klein is the default. It is chosen by model_speed 'klein' with NO checkpoint pinned (the
// backend finds its files); every other model is chosen by checkpoint. Styles keep the same keys on
// every model, but Klein has its own LoRAs and flavors, which the API sends as `style.klein`.

export const DEFAULT_MODEL_SPEED = 'klein'

const isKleinFile = f => /klein/i.test(f || '') && /flux[ ._-]?3/i.test(f || '')

export const isKlein = (modelSpeed, checkpoint) =>
  checkpoint ? isKleinFile(checkpoint) : modelSpeed === 'klein'

export const hasKleinModel = checkpoints => (checkpoints || []).some(c => c.type === 'Klein')

// The LoRAs, flavors and badge to show for a style on the active model.
export function styleView(style, klein) {
  if (!klein || !style.klein || style.required_checkpoint_type) {
    return {
      loras: style.loras || [], variants: style.variants || [], mix: true,
      ready: !!style.ready, partial: !!style.partial,
      statusLabel: style.ready ? '✓ Ready' : style.partial ? '~ Partial' : '○ Prompt-only',
      statusColor: style.ready ? '#4ade80' : style.partial ? '#eab308' : '#78716c',
    }
  }
  const k = style.klein
  const loras = [...k.loras, ...k.variants.flatMap(v => v.loras)]
    .filter((l, i, all) => all.findIndex(o => o.label === l.label) === i)
  const missing = loras.some(l => !l.installed)
  return {
    // Every style works on Klein from its prompt; a LoRA only sharpens it, so none is "missing".
    loras, variants: k.variants, mix: k.mix, ready: true, partial: false,
    statusLabel: missing ? '✓ Ready · extra LoRA available' : loras.length ? '✓ Ready · with LoRA' : '✓ Ready',
    statusColor: '#4ade80',
  }
}
