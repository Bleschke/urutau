// Autor: Brian Leschke — https://github.com/bleschke
import { useEffect, useMemo, useState } from 'react'
import type { GnssData } from './api'
import { api } from './api'
import { ago, useNow } from './decoderUtil'
import { fmtNum, t } from './i18n'
import { ObjectMap } from './ObjectMap'
import type { MapItem } from './ObjectMap'

type Props = { visible: boolean; center: [number, number] }

/** Cor por fração de aeronaves com navegação degradada na célula. */
function cellColor(frac: number): string {
  if (frac >= 0.3) return '#ef4444' // vermelho — jamming provável
  if (frac >= 0.15) return '#f97316' // laranja
  if (frac >= 0.05) return '#eab308' // amarelo
  return '#22c55e' // verde — saudável
}

export function Gnss({ visible, center }: Props) {
  const [hours, setHours] = useState(24)
  const [data, setData] = useState<GnssData | null>(null)
  const [err, setErr] = useState('')
  const now = useNow()

  useEffect(() => {
    if (!visible) return
    let alive = true
    const load = async () => {
      try {
        const d = await api.gnss(hours)
        if (alive) {
          setData(d)
          setErr('')
        }
      } catch (e) {
        if (alive) setErr(String(e))
      }
    }
    load()
    const id = setInterval(load, 30000)
    return () => {
      alive = false
      clearInterval(id)
    }
  }, [visible, hours])

  const items: MapItem[] = useMemo(() => {
    if (!data) return []
    return data.cells.map((c) => ({
      key: `${c.lat},${c.lon}`,
      lat: c.lat,
      lon: c.lon,
      label: t('{pct}% degradado · {n} aeronaves', {
        pct: Math.round(c.frac * 100),
        n: c.total,
      }),
      color: cellColor(c.frac),
      shape: 'diamond' as const,
      stale: now - c.last_ts > 3600,
    }))
  }, [data, now])

  const worst = useMemo(
    () => (data ? data.cells.filter((c) => c.frac >= 0.05).slice(0, 40) : []),
    [data],
  )
  const sum = data?.summary

  return (
    <>
      <section className="panel dec-panel">
        <div className="panel-head">
          <h2>{t('Zonas de interferência de GNSS')}</h2>
          <p>
            {t(
              'Derivado da qualidade de posição (NIC/NACp) que as aeronaves transmitem por ADS-B. Quando o GPS está sendo interferido ou falsificado, esses valores caem — agregando por região obtém-se um mapa de prováveis zonas de jamming. É um indicador estatístico, não uma prova; poucas aeronaves numa célula são apenas ruído.',
            )}
          </p>
        </div>
        <div className="dec-form">
          <label>
            {t('Janela')}
            <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
              <option value={6}>{t('6 h')}</option>
              <option value={24}>{t('24 h')}</option>
              <option value={168}>{t('7 d')}</option>
            </select>
          </label>
        </div>
        <div className="range-stats dec-cards">
          <div className="card">
            {t('Células')}
            <b>{sum?.cells ?? 0}</b>
          </div>
          <div className="card">
            {t('Zonas degradadas')}
            <b className={sum && sum.degraded_cells > 0 ? 'glow' : ''}>{sum?.degraded_cells ?? 0}</b>
          </div>
          <div className="card">
            {t('Pior célula')}
            <b>{sum ? `${Math.round(sum.worst_frac * 100)}%` : '—'}</b>
          </div>
          <div className="card">
            {t('Amostras')}
            <b>{sum?.aircraft_samples ?? 0}</b>
          </div>
        </div>
        {data ? (
          <p className="muted gnss-params">
            {t(
              'Limiar: NIC/NACp abaixo de {thr} conta como degradado · só aeronaves acima de {alt} ft · célula de {deg}°',
              { thr: data.thresh, alt: fmtNum(data.min_alt_ft, 0), deg: data.cell_deg },
            )}
          </p>
        ) : null}
        {err ? <p className="login-error">{err}</p> : null}
      </section>

      <section className="panel">
        <div className="gnss-legend">
          <span>
            <i style={{ background: '#22c55e' }} />
            {t('saudável')}
          </span>
          <span>
            <i style={{ background: '#eab308' }} />
            5–15%
          </span>
          <span>
            <i style={{ background: '#f97316' }} />
            15–30%
          </span>
          <span>
            <i style={{ background: '#ef4444' }} />
            {t('≥30% (jamming provável)')}
          </span>
        </div>
        <div className="map-wrap">
          <ObjectMap center={center} items={items} visible={visible} zoom={6} fitOnce />
        </div>
      </section>

      <section className="panel dl-messages">
        <div className="panel-head">
          <h2>{t('Células mais afetadas')}</h2>
        </div>
        <div className="table-wrap">
          <table className="ac-table">
            <thead>
              <tr>
                <th>{t('Local (lat, lon)')}</th>
                <th>{t('Aeronaves')}</th>
                <th>{t('Degradadas')}</th>
                <th>{t('Fração')}</th>
                <th>{t('Visto')}</th>
              </tr>
            </thead>
            <tbody>
              {worst.map((c) => (
                <tr key={`${c.lat},${c.lon}`}>
                  <td>
                    <code>
                      {fmtNum(c.lat, 2)}, {fmtNum(c.lon, 2)}
                    </code>
                  </td>
                  <td>{c.total}</td>
                  <td>{c.bad}</td>
                  <td style={{ color: cellColor(c.frac), fontWeight: 600 }}>
                    {Math.round(c.frac * 100)}%
                  </td>
                  <td>{ago(c.last_ts)}</td>
                </tr>
              ))}
              {!worst.length ? (
                <tr>
                  <td colSpan={5} className="muted">
                    {t('Nenhuma zona degradada na janela — bom sinal.')}
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </section>
    </>
  )
}
