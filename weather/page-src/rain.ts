// Rain warnings for one person, on this device (off until they switch it on in the Weather pane): every ten minutes,
// where the device is, the server asks Open-Meteo whether rain or snow starts within the next 45 minutes, and says so
// once for each shower. Nothing is asked while rfblur is dark, and nothing when the device cannot tell where it is.
const EVERY = 10 * 60 * 1000, AHEAD = 45 * 60
let timer: any = null, told = 0

export const rainKey = (rfblur: any) => 'rfblur-weather-rain:' + (rfblur.me()?.name || '')
export const rainOn = (rfblur: any) => localStorage.getItem(rainKey(rfblur)) === '1'

function here(): Promise<{ lat: number; lon: number } | null> {
  return new Promise((ok) => {
    if (!('geolocation' in navigator)) return ok(null)
    navigator.geolocation.getCurrentPosition((p) => ok({ lat: p.coords.latitude, lon: p.coords.longitude }), () => ok(null), { maximumAge: 300000, timeout: 20000 })
  })
}

export async function checkRain(rfblur: any, at?: { lat: number; lon: number } | null) {
  if (!rainOn(rfblur) || rfblur.dark()) return null
  const p = at || (await here())
  if (!p) return null
  // a failed request says why (the server's own message), so the pane does not blame the position
  const s = await rfblur.api(`/api/weather/soon?lat=${p.lat.toFixed(3)}&lon=${p.lon.toFixed(3)}`).catch((e: any) => ({ error: e?.message || String(e) }))
  if (!s || s.error || s.wet_now || !s.starts) return s
  const mins = Math.max(0, Math.round((s.starts - Date.now() / 1000) / 60))
  if (mins * 60 <= AHEAD && s.starts !== told) {
    told = s.starts
    const text = mins < 10 ? 'Rain here within 10 minutes.' : `Rain here in about ${Math.round(mins / 5) * 5} minutes.`
    rfblur.say(text)
    rfblur.map.show('rain', { text, tone: 'warn', buttons: [{ id: 'ok', label: 'OK' }] }, () => rfblur.map.hide('rain'))
    try { navigator.vibrate?.([200, 100, 200]) } catch {}
  }
  return s
}

export function startRain(rfblur: any) {
  stopRain()
  if (!rainOn(rfblur)) return
  checkRain(rfblur)
  timer = setInterval(() => checkRain(rfblur), EVERY)
}
export function stopRain() { if (timer) clearInterval(timer); timer = null }
