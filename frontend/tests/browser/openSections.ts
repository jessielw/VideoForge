import type { Page } from '@playwright/test'

/** Open every closed section on the page. The locator only matches closed ones, so each click shortens its list
 *  (one click can open several): always take the first one left, never an index from an earlier count. */
export async function openSections(page: Page) {
  const closed = page.locator('details:not([open]) > summary')
  while (await closed.count()) await closed.first().click()
}
