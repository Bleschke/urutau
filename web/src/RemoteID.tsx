// Autor: Brian Leschke — https://github.com/bleschke
import { useMemo, useState } from 'react'
import type { StationStatus } from './api'
import { api } from './api'
import { ago, useConfigOnce, useNow, useObs } from './decoderUtil'
import { fmtNum, t } from './i18n'
import { ObjectMap } from './ObjectMap'
import type { MapItem } from './ObjectMap'
import { useAuth } from './useAuth'

type Props = { status: StationStatus | null; visible: boolean; center: [number, number]; flash: (m: string) => void }

const str = (v: unknown) => (typeof v === 'string' ? v : '')

export function RemoteID({ status, visible, center, flash }: Props) {
  const { canControl } = useAuth()
  const [enabled, setEnabled] = useState(false)
  const [ble, setBle] = useState(false)
  const { objects, stats } = useObs('remoteid', { visible, running: enabled, sinceH: 6 })
  const now = useNow()

  useConfigOnce(status, (c) => {
    setEnabled(!!c.remoteid_enabled)
    setBle(!!c.remoteid_ble)
  })

  const save = async (patch: { remoteid_enabled?: boolean; remoteid_ble?: boolean }) => {
    try {
      await api.saveConfig(patch)
      flash(t('Configuração salva'))
    } catch (e) {
      flash(String(e))
    }
  }

  const items: MapItem[] = useMemo(() => {
    const out: MapItem[] = []
    for (const o of objects) {
      if (o.lat != null && o.lon != null) {
        out.push({ key: o.key, lat: o.lat, lon: o.lon, label: o.key, color: '#f97316',
          rotation: typeof o.data.heading === 'number' ? (o.data.heading as number) : null,
          stale: now - o.last_ts > 120 })
      }
      const ola = o.data.op_lat as number | undefined
      const olo = o.data.op_lon as number | undefined
      if (typeof ola === 'number' && typeof olo === 'number') {
        out.push({ key: `${o.key}-op`, lat: ola, lon: olo, label: t('operador de {k}', { k: o.key }),
          color: '#a855f7', shape: 'diamond', stale: now - o.last_ts > 120 })
      }
    }
    return out
  }, [objects, now, t])

  return (
    <>
      <section className="panel dec-panel">
        <div className="panel-head">
          <h2>{t('Drone Remote ID')}</h2>
          <p>{t('A identificação que os drones transmitem por exigência (ASTM F3411) — o ADS-B dos drones. É Wi-Fi/Bluetooth, não RTL-SDR, então precisa de hardware próprio.')}</p>
        </div>
        <div className="dec-form">
          <label className="check">
            <input type="checkbox" checked={enabled} disabled={!canControl} onChange={(e) => { setEnabled(e.target.checked); save({ remoteid_enabled: e.target.checked }) }} />
            {t('Ligar o Remote ID')}
          </label>
          <label className="check" title={t('Precisa de um adaptador Bluetooth LE e da biblioteca bleak na imagem.')}>
            <input type="checkbox" checked={ble} disabled={!canControl || !enabled} onChange={(e) => { setBle(e.target.checked); save({ remoteid_ble: e.target.checked }) }} />
            {t('Varredura Bluetooth LE embutida')}
          </label>
        </div>
        <div className="range-stats dec-cards">
          <div className="card">{t('Drones 6 h')}<b className={enabled ? 'glow' : ''}>{stats?.objects ?? 0}</b></div>
        </div>
      </section>

      <div className="rx-notice">
        <p>{t('Sem hardware de Wi-Fi/Bluetooth, qualquer receptor de Remote ID pode mandar as mensagens para a estação por UDP (bytes ASTM crus ou JSON):')}</p>
        <pre>UDP → {typeof location !== 'undefined' ? location.hostname : 'estação'}:41544</pre>
        <p>{t('Para Wi-Fi em modo monitor, use uma ferramenta externa que alimente essa porta; o Bluetooth LE embutido é experimental e não foi testado com hardware.')}</p>
      </div>

      {items.length ? (
        <section className="panel">
          <div className="map-wrap">
            <ObjectMap center={center} items={items} visible={visible} zoom={11} fitOnce />
          </div>
        </section>
      ) : null}

      <section className="panel dl-messages">
        <div className="panel-head"><h2>{t('Drones')}</h2></div>
        <div className="table-wrap">
          <table className="ac-table">
            <thead>
              <tr>
                <th>{t('ID')}</th>
                <th>{t('Tipo')}</th>
                <th>{t('Alt')}</th>
                <th>{t('Vel. solo')}</th>
                <th>{t('Operador')}</th>
                <th>{t('Visto')}</th>
              </tr>
            </thead>
            <tbody>
              {objects.map((o) => (
                <tr key={o.key}>
                  <td><code>{o.key}</code></td>
                  <td>{str(o.data.ua_type) || '—'}</td>
                  <td>{o.alt != null ? `${Math.round(o.alt)} m` : '—'}</td>
                  <td>{typeof o.data.speed_ms === 'number' ? `${fmtNum(o.data.speed_ms as number, 1)} m/s` : '—'}</td>
                  <td>{typeof o.data.op_lat === 'number' ? `${fmtNum(o.data.op_lat as number, 3)}, ${fmtNum(o.data.op_lon as number, 3)}` : '—'}</td>
                  <td>{ago(o.last_ts)}</td>
                </tr>
              ))}
              {!objects.length ? <tr><td colSpan={6} className="muted">{t('Nenhum drone nas últimas 6 h')}</td></tr> : null}
            </tbody>
          </table>
        </div>
      </section>
    </>
  )
}
