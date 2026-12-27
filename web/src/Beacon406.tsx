// Autor: Brian Leschke — https://github.com/bleschke
import { useMemo, useState } from 'react'
import type { StationStatus } from './api'
import { DecoderPanel, ExportLinks } from './decoderKit'
import { ago, clock, useConfigOnce, useNow, useObs } from './decoderUtil'
import { Icon } from './Icon'
import { fmtNum, t } from './i18n'
import { NumField } from './NumField'
import { ObjectMap } from './ObjectMap'
import type { MapItem } from './ObjectMap'
import { isOn } from './receivers'

type Props = {
  status: StationStatus | null
  busy: boolean
  visible: boolean
  center: [number, number]
  run: (mode: string, opts: { gain?: number; freq?: number }) => Promise<void>
}

const str = (v: unknown) => (typeof v === 'string' ? v : '')

export function Beacon406({ status, busy, visible, center, run }: Props) {
  const running = isOn(status, 'beacon406')
  const { objects, stats } = useObs('beacon406', { visible, running, sinceH: 24 * 30 })
  const [freq, setFreq] = useState(406.0625)
  const [gain, setGain] = useState(40)
  const now = useNow()

  useConfigOnce(status, (c) => {
    if (c.beacon406_freq_mhz != null) setFreq(c.beacon406_freq_mhz)
    if (c.beacon406_gain != null) setGain(c.beacon406_gain)
  })

  const items: MapItem[] = useMemo(
    () =>
      objects.filter((o) => o.lat != null && o.lon != null).map((o) => ({
        key: o.key, lat: o.lat!, lon: o.lon!, label: o.key,
        color: o.data.test ? '#38bdf8' : '#ef4444', shape: 'diamond' as const, stale: now - o.last_ts > 3600,
      })),
    [objects, now],
  )

  return (
    <>
      <DecoderPanel
        title={t('Balizas de emergência 406')}
        desc={t('Balizas COSPAS-SARSAT (EPIRB, ELT, PLB) em 406 MHz. Mostra tipo, país, o 15 Hex ID e uma posição aproximada. Não identifica o dono e não substitui o serviço de busca e salvamento.')}
        mode="beacon406"
        status={status}
        busy={busy}
        stats={stats}
        onStart={() => run('beacon406', { freq, gain })}
        onStop={() => run('adsb', {})}
        startLabel={t('Escutar {f}', { f: fmtNum(freq, 3) })}
        cards={[{ label: t('Balizas 30 d'), value: stats?.objects ?? 0 }]}
        empty={t('Nada ainda. As balizas só transmitem quando acionadas; a maioria do que se ouve são autotestes.')}
        logLabel="rtl_sdr | beacon406"
        extra={<ExportLinks dataset="beacon406" />}
      >
        <label>
          {t('Frequência (MHz)')}
          <NumField value={freq} digits={4} onChange={setFreq} />
        </label>
        <label>
          {t('Ganho (dB)')}
          <NumField value={gain} digits={1} onChange={setGain} />
        </label>
      </DecoderPanel>

      <div className="rx-notice">
        <p>
          <Icon name="alert" /> {t('Não é um sistema de busca e salvamento. Se decodificar uma ativação real (não um teste), ligue para a Guarda Costeira ou o AFRCC. A posição é aproximada (~15 min de arco). O cadastro que liga o ID ao dono é restrito às autoridades.')}
        </p>
      </div>

      {items.length ? (
        <section className="panel">
          <div className="map-wrap">
            <ObjectMap center={center} items={items} visible={visible} zoom={4} fitOnce />
          </div>
        </section>
      ) : null}

      <section className="panel dl-messages">
        <div className="panel-head">
          <h2>{t('Balizas recebidas')}</h2>
        </div>
        <div className="table-wrap">
          <table className="dl-table">
            <thead>
              <tr>
                <th>{t('Hora')}</th>
                <th>{t('Situação')}</th>
                <th>{t('Tipo')}</th>
                <th>{t('País')}</th>
                <th>15 Hex ID</th>
                <th>{t('Posição')}</th>
              </tr>
            </thead>
            <tbody>
              {objects.map((o) => (
                <tr key={o.key}>
                  <td>{clock(o.last_ts)} <span className="muted">· {ago(o.last_ts)}</span></td>
                  <td className={o.data.test ? 'muted' : 'warn-text'}>{o.data.test ? t('teste') : t('ativação')}</td>
                  <td>{str(o.data.protocol)}</td>
                  <td>{str(o.data.country_name)}</td>
                  <td><code>{o.key}</code></td>
                  <td>{o.lat != null ? `${fmtNum(o.lat, 2)}, ${fmtNum(o.lon!, 2)}` : '—'}</td>
                </tr>
              ))}
              {!objects.length ? <tr><td colSpan={6} className="muted">{t('Nenhuma baliza gravada')}</td></tr> : null}
            </tbody>
          </table>
        </div>
      </section>
    </>
  )
}
