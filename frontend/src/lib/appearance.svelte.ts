// The chosen look (light or dark, palette, corners, density): saved in the active profile, applied to <html> at
// once. This browser keeps a copy for the first paint (main.ts calls apply() before the app mounts, so there is
// no flash of the default look) and for the login page.
import { setMode, userPrefersMode } from 'mode-watcher'
import { api } from './api'
import {
  ACCENT_KEY,
  DEFAULT_DENSITY,
  DEFAULT_PALETTE,
  DENSITY_KEY,
  IN_PROFILE_KEY,
  OLED_KEY,
  accentForeground,
  densityScale,
  normalizeAccent,
  normalizeDensity,
  normalizeMode,
  type AppearanceSettings,
  type DensityId,
  type ModeId,
  DEFAULT_RADIUS,
  PALETTE_KEY,
  RADIUS_KEY,
  normalizePalette,
  normalizeRadius,
  radiusRem,
  type PaletteId,
  type RadiusId,
} from './appearance'
import { login } from './auth.svelte'
import { saves } from './saves'

function read(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function write(key: string, value: string): void {
  try {
    localStorage.setItem(key, value)
  } catch {
    /* storage blocked: the profile still has it, only the first paint is the default look */
  }
}

class Appearance {
  #palette = $state<PaletteId>(normalizePalette(read(PALETTE_KEY)))
  #radius = $state<RadiusId>(normalizeRadius(read(RADIUS_KEY)))
  #density = $state<DensityId>(normalizeDensity(read(DENSITY_KEY)))
  #accent = $state<string | null>(normalizeAccent(read(ACCENT_KEY)))
  #oled = $state(read(OLED_KEY) === '1')
  #edits = 0 // changes made here: a look read from the server before one is out of date
  #waiting = false // a save is queued but not sent: it takes any later change along

  get mode(): ModeId {
    return userPrefersMode.current
  }
  set mode(mode: ModeId) {
    this.#change({ mode })
  }

  get palette(): PaletteId {
    return this.#palette
  }
  set palette(palette: PaletteId) {
    this.#change({ palette })
  }

  get radius(): RadiusId {
    return this.#radius
  }
  set radius(radius: RadiusId) {
    this.#change({ radius })
  }

  get density(): DensityId {
    return this.#density
  }
  set density(density: DensityId) {
    this.#change({ density })
  }

  get accent(): string | null {
    return this.#accent
  }
  set accent(accent: string | null) {
    this.#change({ accent })
  }

  get oled(): boolean {
    return this.#oled
  }
  set oled(oled: boolean) {
    this.#change({ oled })
  }

  get current(): AppearanceSettings {
    return {
      mode: this.mode,
      palette: this.#palette,
      radius: this.#radius,
      density: this.#density,
      accent: this.#accent,
      oled: this.#oled,
    }
  }

  get isDefault(): boolean {
    return (
      this.mode === 'system' &&
      this.#palette === DEFAULT_PALETTE &&
      this.#radius === DEFAULT_RADIUS &&
      this.#density === DEFAULT_DENSITY &&
      this.#accent === null &&
      !this.#oled
    )
  }

  reset(): void {
    this.#change(null)
  }

  /** Show a profile's look; none chosen in it is the default one. */
  show(look: Partial<AppearanceSettings> | null | undefined): void {
    this.#palette = normalizePalette(look?.palette)
    this.#radius = normalizeRadius(look?.radius)
    this.#density = normalizeDensity(look?.density)
    this.#accent = normalizeAccent(look?.accent)
    this.#oled = look?.oled === true
    write(PALETTE_KEY, this.#palette)
    write(RADIUS_KEY, this.#radius)
    write(DENSITY_KEY, this.#density)
    write(ACCENT_KEY, this.#accent ?? '')
    write(OLED_KEY, this.#oled ? '1' : '0')
    setMode(normalizeMode(look?.mode))
    this.apply()
  }

  /** Show the active profile's look, as the app starts or reconnects. */
  async load(): Promise<void> {
    const edits = this.#edits
    try {
      const { appearance: look } = await api.config()
      if (edits !== this.#edits || saves.error) return
      // A look chosen before profiles kept it is only in this browser: it becomes the active profile's.
      if (look === null && !read(IN_PROFILE_KEY) && !this.isDefault) return this.#save()
      this.show(look)
      write(IN_PROFILE_KEY, '1')
    } catch {
      /* this browser's copy stays */
    }
  }

  #change(changes: Partial<AppearanceSettings> | null): void {
    this.show(changes && { ...this.current, ...changes })
    this.#edits++
    if (!login.needed) this.#save() // the login page's theme button: this browser only, until the login
  }

  #save(): void {
    if (this.#waiting) return
    this.#waiting = true
    saves
      .add(() => {
        this.#waiting = false
        return api.saveConfig({ appearance: this.current })
      })
      .then(() => write(IN_PROFILE_KEY, '1'))
      .catch(() => {
        this.#waiting = false
        return this.load() // the unsaved change was discarded: back to the profile's look
      })
  }

  apply(): void {
    if (typeof document === 'undefined') return
    const root = document.documentElement
    // Not data-theme: mode-watcher sets that one, to its own (empty) theme.
    if (this.#palette === DEFAULT_PALETTE) root.removeAttribute('data-palette')
    else root.setAttribute('data-palette', this.#palette)
    if (this.#radius === DEFAULT_RADIUS) root.style.removeProperty('--radius')
    else root.style.setProperty('--radius', `${radiusRem(this.#radius)}rem`)
    // Density scales the root font size, so every rem-based size and gap follows.
    if (this.#density === DEFAULT_DENSITY) root.style.removeProperty('font-size')
    else root.style.fontSize = `${densityScale(this.#density) * 100}%`
    if (this.#oled) root.setAttribute('data-oled', '')
    else root.removeAttribute('data-oled')
    // A custom accent beats the palette's, in light and dark alike.
    for (const name of ['--primary', '--ring', '--primary-foreground']) root.style.removeProperty(name)
    if (this.#accent) {
      root.style.setProperty('--primary', this.#accent)
      root.style.setProperty('--ring', this.#accent)
      root.style.setProperty('--primary-foreground', accentForeground(this.#accent))
    }
  }
}

export const appearance = new Appearance()
