import type { AuthStatus } from '../../src/lib/auth.svelte.ts'

// GET /api/auth/status with no login set up: what every page asks for (the sidebar's Log out button).
export const authStatus: AuthStatus = {
  enabled: false,
  required: false,
  logged_in: false,
  local: true,
  mode: null,
  username: null,
  api_key: null,
  trust_cgnat: false,
  listening_locally: true,
}
