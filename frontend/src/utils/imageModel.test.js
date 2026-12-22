import { describe, expect, it } from 'vitest'
import { hasKleinModel, isKlein, styleView } from './imageModel'

const lora = (label, installed) => ({ label, installed })
const style = {
  key: 'cyberpunk', ready: false, partial: true, loras: [lora('Cyberpunk CG', false)],
  variants: [{ label: 'Neon CG', ready: false }],
  klein: { loras: [], mix: true, variants: [
    { label: 'Neon CG', ready: true, loras: [] },
    { label: '90s Anime Film', ready: true, loras: [lora('90s Anime Film', false)] },
  ] },
}

describe('isKlein', () => {
  it('follows model_speed until a checkpoint is pinned, and then the checkpoint', () => {
    expect(isKlein('klein', '')).toBe(true)
    expect(isKlein('quality', '')).toBe(false)
    expect(isKlein('klein', 'illustriousXL.safetensors')).toBe(false)
    expect(isKlein('quality', 'flux3-image-klein-int8-convrot.safetensors')).toBe(true)
  })
  it('does not mistake FLUX.2 Klein for FLUX 3 Klein', () => {
    expect(isKlein('quality', 'flux-2-klein-9b.safetensors')).toBe(false)
  })
})

describe('styleView', () => {
  it('shows the FLUX.1 LoRAs on FLUX.1 and the Klein ones on Klein', () => {
    expect(styleView(style, false).loras.map(l => l.label)).toEqual(['Cyberpunk CG'])
    expect(styleView(style, true).loras.map(l => l.label)).toEqual(['90s Anime Film'])
  })
  it('is always usable on Klein, even with no LoRA downloaded', () => {
    const v = styleView(style, true)
    expect(v.ready).toBe(true)
    expect(v.statusLabel).toMatch(/extra LoRA/)
    expect(v.variants.every(x => x.ready)).toBe(true)
  })
  it('keeps the SDXL view for a style that needs SDXL', () => {
    expect(styleView({ ...style, required_checkpoint_type: 'sdxl' }, true).statusLabel).toBe('~ Partial')
  })
})

it('finds Klein in the checkpoint list by type', () => {
  expect(hasKleinModel([{ type: 'FLUX' }, { type: 'Klein' }])).toBe(true)
  expect(hasKleinModel([])).toBe(false)
})
