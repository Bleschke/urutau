// Autor: Brian Leschke — https://github.com/bleschke
import { useEffect, useState } from 'react'
import { api } from './api'
import type { ObsMessage, StationStatus, TwoTonePair } from './api'
import { DecoderPanel, ExportLinks } from './decoderKit'
import { clock, useConfigOnce, useObs } from './decoderUtil'
import { fmtNum, t } from './i18n'
import { NumField } from './NumField'
import { isOn } from './receivers'
import { useAuth } from './useAuth'

type Props = {
  status: StationStatus | null
  busy: boolean
  visible: boolean
  flash: (m: string) => void
  run: (mode: string, opts: { gain?: number; freq?: number }) => Promise<void>
}

export function TwoTone({ status, busy, visible, flash, run }: Props) {
  const { canControl } = useAuth()
  const running = isOn(status, 'twotone')
  const { stats } = useObs('twotone', { visible, running, sinceH: 24 * 7 })
  const [freq, setFreq] = useState(154.265)
  const [gain, setGain] = useState(40)
  const [record, setRecord] = useState(false)
  const [pairs, setPairs] = useState<TwoTonePair[]>([])
  const [msgs, setMsgs] = useState<ObsMessage[]>([])

  useConfigOnce(status, (c) => {
    if (c.two_tone_freq_mhz != null) setFreq(c.two_tone_freq_mhz)
    if (c.two_tone_gain != null) setGain(c.two_tone_gain)
    setRecord(!!c.two_tone_record)
    setPairs(c.two_tone_pairs ?? [])
  })

  useEffect(() => {
    if (!visible && !running) return
    const load = () => api.obsMessages('twotone', { limit: 100 }).then(setMsgs).catch(() => {})
    load()
    const id = setInterval(load, running ? 4000 : 15_000)
    return () => clearInterval(id)
  }, [visible, running])

  const savePairs = async (next: TwoTonePair[], rec?: boolean) => {
    setPairs(next)
    try {
      await api.saveConfig({ two_tone_pairs: next, ...(rec != null ? { two_tone_record: rec } : {}) })
      flash(t('Configuração salva'))
    } catch (e) {
      flash(String(e))
    }
  }

  return (
    <>
      <DecoderPanel
        title={t('Two-tone · despacho')}
        desc={t('Detecta o toque two-tone (Quick Call II) que aciona os pagers de bombeiros e SAMU: qual corporação foi chamada e quando, como um scanner. Não lê mensagens de pessoas.')}
        mode="twotone"
        status={status}
        busy={busy}
        stats={stats}
        onStart={() => run('twotone', { freq, gain })}
        onStop={() => run('adsb', {})}
        startLabel={t('Escutar {f}', { f: fmtNum(freq, 3) })}
        cards={[{ label: t('Toques 7 d'), value: stats?.messages ?? 0 }]}
        empty={t('Nada ainda. Sintonize a frequência de despacho da sua região (VHF ou UHF).')}
        logLabel="rtl_fm | two-tone"
        extra={<ExportLinks dataset="twotone" />}
      >
        <label>
          {t('Frequência (MHz)')}
          <NumField value={freq} digits={3} onChange={setFreq} />
        </label>
        <label>
          {t('Ganho (dB)')}
          <NumField value={gain} digits={1} onChange={setGain} />
        </label>
        <label className="check" title={t('Depende das regras de monitoramento da sua região.')}>
          <input
            type="checkbox"
            checked={record}
            disabled={!canControl}
            onChange={(e) => {
              setRecord(e.target.checked)
              savePairs(pairs, e.target.checked)
            }}
          />
          {t('Gravar o áudio do despacho após o toque')}
        </label>
      </DecoderPanel>

      <section className="panel">
        <div className="panel-head">
          <h2>{t('Corporações')}</h2>
          <p>{t('Dê um nome a cada par de tons. O que não estiver na lista aparece pelos próprios tons.')}</p>
        </div>
        <div className="table-wrap">
          <table className="ac-table">
            <thead>
              <tr>
                <th>{t('Tom A (Hz)')}</th>
                <th>{t('Tom B (Hz)')}</th>
                <th>{t('Nome')}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {pairs.map((p, i) => (
                <tr key={i}>
                  <td><NumField value={p.a} digits={1} onChange={(v) => setPairs(pairs.map((x, j) => (j === i ? { ...x, a: v } : x)))} /></td>
                  <td><NumField value={p.b} digits={1} onChange={(v) => setPairs(pairs.map((x, j) => (j === i ? { ...x, b: v } : x)))} /></td>
                  <td><input value={p.label} onChange={(e) => setPairs(pairs.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)))} /></td>
                  <td><button type="button" className="icon-btn" disabled={!canControl} onClick={() => savePairs(pairs.filter((_, j) => j !== i))}>×</button></td>
                </tr>
              ))}
              {!pairs.length ? (
                <tr><td colSpan={4} className="muted">{t('Nenhuma corporação cadastrada')}</td></tr>
              ) : null}
            </tbody>
          </table>
        </div>
        <div className="row">
          <button type="button" disabled={!canControl} onClick={() => setPairs([...pairs, { a: 0, b: 0, label: '' }])}>{t('Adicionar')}</button>
          <button type="button" className="primary" disabled={!canControl} onClick={() => savePairs(pairs)}>{t('Salvar')}</button>
        </div>
      </section>

      <section className="panel dl-messages">
        <div className="panel-head">
          <h2>{t('Toques')}</h2>
        </div>
        <div className="table-wrap">
          <table className="dl-table">
            <thead>
              <tr>
                <th>{t('Hora')}</th>
                <th>{t('Corporação')}</th>
                <th>{t('Tons')}</th>
              </tr>
            </thead>
            <tbody>
              {msgs.map((m) => (
                <tr key={m.id}>
                  <td>{clock(m.ts)}</td>
                  <td>{m.key}</td>
                  <td className="muted">{typeof m.data.a === 'number' ? `${fmtNum(m.data.a as number, 1)} / ${fmtNum(m.data.b as number, 1)} Hz` : ''}</td>
                </tr>
              ))}
              {!msgs.length ? <tr><td colSpan={3} className="muted">{t('Nenhum toque gravado')}</td></tr> : null}
            </tbody>
          </table>
        </div>
      </section>
    </>
  )
}
