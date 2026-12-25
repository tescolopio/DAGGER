// Keep this module browser-native so the control plane can serve /registry directly.
let sessionBootstrapped = false
let sessionRevision = ""
const sessionRenewal = { pending: false, promise: Promise.resolve() }
const sessionRevisionKey = 'dagger-api-session-revision'

function storedSessionRevision() {
  try {
    return localStorage.getItem(sessionRevisionKey) || ""
  } catch (error) {
    if (!(error instanceof DOMException) || error.name !== 'SecurityError') throw error
    console.warn('Session coordination storage is unavailable; using per-tab recovery.')
    return ""
  }
}

async function ensureSession(failedRevision = "") {
  if (sessionRenewal.pending) return sessionRenewal.promise
  const previousRevision = failedRevision || storedSessionRevision()
  if (sessionBootstrapped && (!failedRevision || failedRevision !== (storedSessionRevision() || sessionRevision))) return
  sessionRenewal.pending = true
  sessionRenewal.promise = (async () => {
    try {
      const renew = async () => {
        const currentRevision = storedSessionRevision()
        if (currentRevision && currentRevision !== previousRevision) {
          sessionRevision = currentRevision
          sessionBootstrapped = true
          return
        }
        const response = await fetch('/api/auth/session', { credentials: 'same-origin' })
        if (!response.ok) throw new Error(response.statusText || 'Could not authenticate session')
        sessionRevision = crypto.randomUUID()
        try {
          localStorage.setItem(sessionRevisionKey, sessionRevision)
        } catch (error) {
          if (!(error instanceof DOMException) || !['SecurityError', 'QuotaExceededError'].includes(error.name)) throw error
          console.warn('Session coordination storage is unavailable; using per-tab recovery.')
        }
        sessionBootstrapped = true
      }
      if (navigator.locks) await navigator.locks.request('dagger-api-session-renewal', renew)
      else await renew()
    } catch (error) {
      sessionBootstrapped = false
      throw error
    } finally {
      sessionRenewal.pending = false
    }
  })()
  return sessionRenewal.promise
}

async function request(path = "", method = "GET", body = "") {
  await ensureSession()
  const revision = storedSessionRevision() || sessionRevision
  const send = () => fetch(path, {
    method,
    credentials: 'same-origin',
    ...(body && { headers: { "Content-Type": "application/json" }, body }),
  })
  let response = await send()
  if (response.status === 401) {
    await ensureSession(revision)
    if (method === 'GET' || method === 'HEAD') response = await send()
  }
  const data = await response.json()
  if (!response.ok) throw new Error(data.detail || response.statusText)
  return data
}

export class RegistryView extends HTMLElement {
  notice = document.createElement("p")
  content = document.createElement("fieldset")

  connectedCallback() {
    this.innerHTML = `
      <style>
        body { margin:0; background:#10151e; color:#edf3fd; font:16px/1.5 system-ui,sans-serif }
        dagger-registry { display:block; max-width:900px; margin:auto; padding:3rem 5% }
        a, [role=status] { color:#78e0cb }
        h1,h2 { letter-spacing:-.03em; margin-bottom:.35rem }
        p { color:#aabbd0; margin:.4rem 0; min-height:1.5em }
        fieldset { margin:0; border:0; padding:0; min-width:0 }
        article,form { display:flex; align-items:center; flex-wrap:wrap; gap:.75rem;
          border-bottom:1px solid #313c50; padding:1rem 0 }
        article span,form label { flex:1 1 14rem; overflow-wrap:anywhere }
        small,details { display:block; color:#aabbd0; margin-top:.2rem }
        details { flex-basis:100%; font-size:.9rem; overflow-wrap:anywhere }
        summary { cursor:pointer; color:#78e0cb }
        ul { margin:.5rem 0 0; padding-left:1.25rem }
        button,select { padding:.6rem .8rem; font:inherit; border-radius:.5rem;
          border:1px solid #44556e; color:inherit; background:#192232; cursor:pointer }
        select { min-width:0; max-width:100%; flex:1 1 18rem }
        button:hover { border-color:#78e0cb }
        button:disabled { opacity:.5; cursor:default }
      </style>
      <a href="/">← DAGGER</a>
      <h1>Model registry</h1>
      <p>Discover models, then choose a provider and model for each role.
        If a model becomes unavailable, DAGGER keeps your choice and uses an eligible fallback.</p>`
    this.notice.setAttribute("role", "status")
    this.append(this.notice, this.content)
    void this.refresh()
  }

  async refresh(path = "", body = "") {
    this.content.disabled = true
    this.notice.textContent = body ? "Saving…" : path ? "Discovering models…" : "Loading…"
    try {
      const result = path ? await request(path, body ? "PUT" : "POST", body) : null
      const [{ providers }, { roles }] = await Promise.all([
        request("/api/providers/status"), request("/api/roles"),
      ])
      this.content.innerHTML = "<h2>Role assignments</h2>"
      for (const { role, provider_id, model_id } of roles) {
        const form = document.createElement("form")
        const label = document.createElement("label")
        label.htmlFor = role
        label.textContent = role
        const current = document.createElement("small")
        current.textContent = provider_id + " / " + model_id
        label.append(current)
        const select = document.createElement("select")
        select.id = role
        select.required = true
        select.add(new Option("Choose an available model", ""))
        const saved = JSON.stringify({ provider_id, model_id })
        for (const provider of providers) {
          for (const model of provider.available_models) {
            if (!model.is_llm) continue
            const value = JSON.stringify({ provider_id: provider.provider_id, model_id: model.model_id })
            select.add(new Option(provider.display_name + " / " + model.model_id, value))
            if (value === saved) select.value = value
          }
        }
        if (!select.value) current.append(" · unavailable")
        const save = document.createElement("button")
        save.textContent = "Save"
        save.setAttribute("aria-label", "Save " + role + " assignment")
        save.disabled = true
        select.onchange = () => { save.disabled = !select.value || select.value === saved }
        form.onsubmit = event => {
          event.preventDefault()
          void this.refresh("/api/roles/" + encodeURIComponent(role), select.value)
        }
        form.append(label, select, save)
        this.content.append(form)
      }
      const heading = document.createElement("h2")
      heading.textContent = "Providers"
      this.content.append(heading)
      for (const provider of providers) {
        const row = document.createElement("article")
        const title = document.createElement("span")
        title.textContent = provider.display_name
        const detail = document.createElement("small")
        detail.textContent = [provider.status, provider.discovery_status,
          provider.available_model_count + " available"].join(" · ")
        title.append(detail)
        const discover = document.createElement("button")
        discover.textContent = "Discover"
        discover.setAttribute("aria-label", "Discover " + provider.display_name + " models")
        discover.onclick = () => void this.refresh("/api/providers/" +
          encodeURIComponent(provider.provider_id) + "/discover")
        row.append(title, discover)
        if (provider.available_models.length) {
          const details = document.createElement("details")
          const summary = document.createElement("summary")
          summary.textContent = "Available models"
          const list = document.createElement("ul")
          for (const model of provider.available_models) {
            const item = document.createElement("li")
            item.textContent = model.model_id + " · " + model.discovery_source +
              (model.is_llm ? "" : " · unavailable for role assignments")
            list.append(item)
          }
          details.append(summary, list)
          row.append(details)
        }
        this.content.append(row)
      }
      this.notice.textContent = body ? "Saved " + result.role :
        result?.discovery_error || result?.detail || ""
    } catch (error) {
      this.notice.textContent = error instanceof Error ? error.message : "Could not load registry"
    } finally {
      this.content.disabled = false
    }
  }
}

customElements.define("dagger-registry", RegistryView)
