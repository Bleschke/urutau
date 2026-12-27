// Autor: Brian Leschke — https://github.com/bleschke
import { Fragment, useEffect, useState } from 'react'
import { api } from './api'
import type { ObsMessage, StationStatus } from './api'
import { DecoderPanel, ExportLinks } from './decoderKit'
import { clock, useConfigOnce, useObs } from './decoderUtil'
import { fmtNum, t } from './i18n'
import { NumField } from './NumField'
import { isOn } from './receivers'

type Props = {
  status: StationStatus | null
  busy: boolean
  visible: boolean
  run: (mode: string, opts: { gain?: number; freq?: number }) => Promise<void>
}

const str = (v: unknown) => (typeof v === 'string' ? v : '')

export function Dapnet({ status, busy, visible, run }: Props) {
  const running = isOn(status, 'dapnet')
  const { stats } = useObs('dapnet', { visible, running, sinceH: 24 * 7 })
  const [freq, setFreq] = useState(439.9875)
  const [gain, setGain] = useState(40)
  const [q, setQ] = useState('')
  const [msgs, setMsgs] = useState<ObsMessage[]>([])
  const [open, setOpen] = useState<number | null>(null)

  useConfigOnce(status, (c) => {
    if (c.dapnet_freq_mhz != null) setFreq(c.dapnet_freq_mhz)
    if (c.dapnet_gain != null) setGain(c.dapnet_gain)
  })

  useEffect(() => {
    if (!visible && !running) return
    const load = () => api.obsMessages('dapnet', { q: q || undefined, limit: 150 }).then(setMsgs).catch(() => {})
    load()
    const id = setInterval(load, running ? 4000 : 15_000)
    return () => clearInterval(id)
  }, [visible, running, q])

  return (
    <>
      <DecoderPanel
        title={t('DAPNET · paging de amador')}
        desc={t('Rede de paging de radioamadores (POCSAG). Operadores licenciados se chamam por indicativo numa rede aberta; a frequência mundial é 439,9875 MHz. Não serve para pagers comerciais.')}
        mode="dapnet"
        status={status}
        busy={busy}
        stats={stats}
        onStart={() => run('dapnet', { freq, gain })}
        onStop={() => run('adsb', {})}
        startLabel={t('Escutar {f}', { f: fmtNum(freq, 4) })}
        cards={[
          { label: t('Indicativos 7 d'), value: stats?.objects ?? 0 },
          { label: t('Páginas gravadas'), value: stats?.messages ?? 0 },
        ]}
        empty={t('Nada ainda. O DAPNET tem pouco tráfego em muitas regiões; páginas de rubricas (notícias) são as mais prováveis.')}
        logLabel="rtl_fm | multimon-ng"
        extra={<ExportLinks dataset="dapnet" />}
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

      <section className="panel dl-messages">
        <div className="panel-head">
          <h2>{t('Páginas')}</h2>
          <p>{t('Indicativos e canais de notícias (rubricas) da rede amadora.')}</p>
        </div>
        <div className="row">
          <input value={q} placeholder={t('indicativo, rubrica ou texto')} onChange={(e) => setQ(e.target.value)} />
        </div>
        <div className="table-wrap">
          <table className="dl-table">
            <thead>
              <tr>
                <th>{t('Hora')}</th>
                <th>{t('Para')}</th>
                <th>{t('Texto')}</th>
              </tr>
            </thead>
            <tbody>
              {msgs.map((m) => {
                const flip = () => setOpen(open === m.id ? null : m.id)
                const rubric = str(m.data.kind) === 'rubric'
                return (
                  <Fragment key={m.id}>
                    <tr
                      className={open === m.id ? 'sel' : ''}
                      tabIndex={0}
                      aria-expanded={open === m.id}
                      onClick={flip}
                      onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), flip())}
                    >
                      <td>{clock(m.ts)}</td>
                      <td>
                        <code>{m.key}</code>
                        {rubric ? <span className="muted"> · {t('rubrica')}</span> : null}
                      </td>
                      <td className="dl-text">{m.text}</td>
                    </tr>
                    {open === m.id ? (
                      <tr className="dl-raw">
                        <td colSpan={3}>
                          <pre>{m.text}</pre>
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                )
              })}
              {!msgs.length ? (
                <tr>
                  <td colSpan={3} className="muted">{t('Nenhuma página gravada')}</td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
      </section>
    </>
  )
}
