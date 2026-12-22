// The installed plugins that have an update, for the app-wide notice.
import { api } from './api'
import type { CatalogPlugin } from './types'

class PluginUpdates {
  found = $state<CatalogPlugin[]>([])

  // The server reads the repositories at most once a day, however often it is asked.
  async look(): Promise<void> {
    const found = await api.pluginUpdates().catch(() => null) // the app works as well without knowing
    if (found) this.found = found
  }
}

export const pluginUpdates = new PluginUpdates()
