// The optional login (Settings > Access). A 401 from any API call shows the login form over the app.
export type AuthMode = 'enabled' | 'local'
export type AuthStatus = {
  enabled: boolean
  required: boolean // this browser must log in
  logged_in: boolean
  local: boolean // this browser's address counts as local
  mode: AuthMode | null
  username: string | null
  listening_locally: boolean // the server only listens on its own computer
}

export const login = $state({ needed: false })
