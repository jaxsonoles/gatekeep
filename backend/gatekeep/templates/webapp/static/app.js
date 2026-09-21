async function api(path) {
  const res = await fetch(path)
  return res.json()
}

async function start() {
  const health = await api('/api/health')
  if (health.missing.length) {
    const notice = document.getElementById('notice')
    notice.textContent = `Needs ${health.missing.join(', ')}: add it on the app's page in gatekeep.`
    notice.hidden = false
  }
  document.getElementById('status').textContent = 'Ready.'
}

start().catch((err) => {
  document.getElementById('status').textContent = `Could not load: ${err}`
})
