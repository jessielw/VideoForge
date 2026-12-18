// Copy text to the clipboard. The Clipboard API exists only in a secure context (https, or localhost), so a
// VideoForge opened over plain http from another machine (Docker on a LAN) falls back to selecting the text in a
// hidden textarea and copying it the old way. Throws when neither works, so callers can say so.
export async function copyText(text: string): Promise<void> {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text)
      return
    } catch {
      /* denied: try the fallback */
    }
  }
  const area = document.createElement('textarea')
  area.value = text
  area.setAttribute('readonly', '')
  area.style.cssText = 'position:fixed;top:0;left:0;opacity:0;pointer-events:none'
  // inside an open dialog, so its focus trap doesn't pull focus back before the copy
  const host = document.activeElement?.closest('dialog, [role="dialog"]') ?? document.body
  const focused = document.activeElement as HTMLElement | null
  host.appendChild(area)
  area.select()
  let ok = false
  try {
    ok = document.execCommand('copy') // deprecated, but the only way to copy outside a secure context
  } finally {
    area.remove()
    focused?.focus({ preventScroll: true })
  }
  if (!ok) throw new Error("The browser didn't allow copying")
}
