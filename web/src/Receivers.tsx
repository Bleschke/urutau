// Autor: Brian Leschke — https://github.com/bleschke
import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import type { ReceiverItem, ReceiversView, StationConfig } from './api'
import { ago } from './decoderUtil'
import { Icon } from './Icon'
import { fmtNum, markApi, t, tApi, tn } from './i18n'
import { rxLabel } from './receivers'

const ROLES: [string, string][] = [
  ['off', markApi('Sem uso')],
  ['main', markApi('Principal: painel, espectro e agenda')],
  ['adsb', markApi('ADS-B · aviões')],
  ['uat', markApi('UAT 978 MHz · aviões nos EUA')],
  ['ais', markApi('AIS · navios')],
  ['acars', 'ACARS'],
  ['vdl2', 'VDL2'],
  ['aprs', 'APRS'],
  ['sonde', markApi('Radiossondas')],
  ['ism', markApi('Sensores ISM')],
  ['sat', markApi('Satélites: Meteor e SSTV')],
  ['stdc', markApi('Inmarsat-C · avisos aos navios')],
  ['aero', markApi('Inmarsat Aero · ACARS por satélite')],
  ['orbcomm', markApi('Orbcomm · posição dos satélites')],
  ['goes', markApi('GOES · imagens do tempo')],
  ['iridium', markApi('Iridium · satélites e ACARS')],
  ['dapnet', markApi('DAPNET · paging de amador')],
  ['twotone', markApi('Two-tone · despacho de bombeiros/SAMU')],
  ['beacon406', markApi('Balizas de emergência 406 MHz')],
  ['wefax', markApi('WEFAX · radiofax HF')],
  ['fm', markApi('Rádio FM')],
  ['airband', markApi('Airband · AM')],
]
const UNIQUE = ['main', 'adsb', 'sat', 'sonde', 'uat', 'stdc', 'aero', 'orbcomm', 'goes', 'iridium']
const SATCOM = ['stdc', 'aero', 'orbcomm', 'goes', 'iridium']
const ONE_FREQ = ['fm', 'airband', 'aprs', 'stdc', 'aero', 'goes', 'iridium', 'dapnet', 'twotone', 'beacon406', 'wefax']
const MANY_FREQS = ['acars', 'vdl2', 'ism']
const SUGGEST: Record<string, string[]> = {
  aprs: ['144.39', '144.8', '144.64', '145.175', '145.57', '145.825'],
  dapnet: ['439.9875'],
  ism: ['315', '433.92', '868.3', '915', '345'],
  airband: ['121.5'],
  wefax: ['4.3179', '8.5039', '12.7899', '9.9825', '16.135', '3.855', '7.880', '4.610', '3.6225'],
  stdc: ['1537.7', '1541.45', '1537.1', '1540.0'],
  aero: ['1545.125', '1545.115', '1546.092'],
  iridium: ['1625.4', '1622'],
}
const STATE: Record<string, string> = {
  running: markApi('rodando'),
  standby: markApi('à espera'),
  starting: markApi('iniciando'),
  waiting: markApi('caiu; vai religar'),
  missing: markApi('fora do USB'),
  pulling: markApi('baixando a imagem'),
  adsb: markApi('no ultrafeeder'),
}

type Draft = { name: string; mode: string; freqs: string; gain: string; rate: number; bias: boolean }
type Props = {
  visible: boolean
  canControl: boolean
  config: StationConfig | null
  flash: (m: string) => void
  onSaved: () => void
  listen: (serial: string) => void
}

const nums = (s: string) =>
  s.replace(/(\d),(\d)/g, '$1.$2').split(/[\s;,]+/).filter(Boolean).map(Number).filter((n) => Number.isFinite(n))
const toDraft = (i: ReceiverItem): Draft => ({
  name: i.name,
  mode: i.mode,
  freqs: i.freqs?.join(' ') ?? (i.freq != null ? String(i.freq) : ''),
  gain: i.gain != null ? String(i.gain) : '',
  rate: i.rate ?? 1200,
  bias: i.bias ?? false,
})

function defaults(mode: string, c: StationConfig | null): { freqs: string; gain: string } {
  const f = (v?: number[] | number) => (v == null ? '' : [v].flat().join(' '))
  if (!c) return { freqs: '', gain: '' }
  const row: Record<string, [string, number | undefined]> = {
    fm: [f(c.fm_freq_mhz), c.fm_gain],
    airband: [f(c.airband_freq_mhz), c.airband_gain],
    aprs: [f(c.aprs_freq_mhz), c.aprs_gain],
    acars: [f(c.acars_freqs), c.datalink_gain],
    vdl2: [f(c.vdl2_freqs), c.datalink_gain],
    ism: [f(c.ism_freqs), c.ism_gain],
    ais: ['', c.ais_gain],
    sonde: ['', c.sonde_gain],
    dapnet: [f(c.dapnet_freq_mhz), c.dapnet_gain],
    twotone: [f(c.two_tone_freq_mhz), c.two_tone_gain],
    beacon406: [f(c.beacon406_freq_mhz), c.beacon406_gain],
    wefax: [f(c.wefax_freq_mhz), c.wefax_gain],
    stdc: [f(c.stdc_freq_mhz), c.satcom_gain],
    aero: [f(c.aero_freq_mhz), c.satcom_gain],
    orbcomm: ['', c.satcom_gain],
    goes: [f(c.goes_freq_mhz), c.satcom_gain],
    iridium: [f(c.iridium_freq_mhz), c.satcom_gain],
  }
  const r = row[mode]
  return { freqs: r?.[0] ?? '', gain: r?.[1] != null ? String(r[1]) : '' }
}

export function Receivers({ visible, canControl, config, flash, onSaved, listen }: Props) {
  const [view, setView] = useState<ReceiversView | null>(null)
  const [edits, setEdits] = useState<Record<string, Draft>>({})
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const dirty = Object.keys(edits).length > 0

  const load = useCallback(() => api.receivers().then(setView).catch(() => {}), [])
  useEffect(() => {
    if (!visible) return
    load()
    const id = setInterval(load, 4000)
    return () => clearInterval(id)
  }, [visible, load])

  const items = view?.items ?? []
  const draftOf = (i: ReceiverItem) => edits[i.serial] ?? toDraft(i)
  const edit = (i: ReceiverItem, patch: Partial<Draft>) => {
    setError('')
    setEdits((e) => ({ ...e, [i.serial]: { ...draftOf(i), ...patch } }))
  }

  const save = async () => {
    setSaving(true)
    setError('')
    try {
      const r = await api.receiversSave(
        items.map((i) => {
          const d = draftOf(i)
          const fl = nums(d.freqs)
          return {
            serial: i.serial,
            name: d.name,
            mode: d.mode,
            freq: ONE_FREQ.includes(d.mode) ? (fl[0] ?? null) : null,
            freqs: MANY_FREQS.includes(d.mode) && fl.length ? fl : null,
            gain: nums(d.gain)[0] ?? null,
            rate: d.mode === 'aero' ? d.rate : null,
            bias: SATCOM.includes(d.mode) && d.bias,
          }
        }),
      )
      if (!r.ok) {
        setError(tApi(r.error ?? ''))
        return
      }
      setView(r)
      setEdits({})
      flash(t('Receptores salvos'))
      onSaved()
    } catch (e) {
      setError(String(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <section className="panel">
      <div className="panel-head">
        <h2>{t('Receptores')}</h2>
        <p>{view ? tn('{n} RTL-SDR no USB', '{n} RTL-SDR no USB', view.count) : '…'}</p>
      </div>
      <p className="hint">
        {t('Dê uma função a cada SDR. Os modos rodam ao mesmo tempo e voltam sozinhos se caírem. O principal continua trocando de modo pelo painel e atendendo a agenda.')}
      </p>

      {view && (view.duplicates.length > 0 || view.blank > 0) ? (
        <div className="rx-notice">
          <p>
            <Icon name="alert" /> {t('Há SDRs com serial repetido ou vazio. Sem um serial próprio não dá para saber qual é qual.')}
          </p>
          <p>{t('Deixe um só plugado, grave o serial, tire e repita com o próximo. Use letras no serial, como SDR-1:')}</p>
          <pre>docker exec -it urutau-api rtl_eeprom -d 0 -s SDR-1</pre>
          <p>{t('O modo em uso ocupa o dongle: antes de gravar, clique em Liberar dongle. Depois, tire e recoloque o SDR.')}</p>
        </div>
      ) : null}

      {view?.low_usb_memory_mb ? (
        <div className="rx-notice">
          <p>
            <Icon name="alert" />{' '}
            {t('O Linux reserva só {n} MB para o USB, pouco para {m} SDRs: alguns podem não abrir. Rode no computador da estação:', { n: view.low_usb_memory_mb, m: view.count })}
          </p>
          <pre>./scripts/usb-memory.sh</pre>
        </div>
      ) : null}

      <div className="rx-list">
        {items.map((i) => {
          const d = draftOf(i)
          const st = view?.status.find((s) => s.serial === i.serial)
          const def = defaults(d.mode, config)
          const saved = st && st.role === d.mode
          const state = !i.present ? 'missing' : saved ? st.state : ''
          const radio = saved && ['fm', 'airband'].includes(st.role) && st.state === 'running'
          return (
            <article key={i.serial} className="rx" aria-label={rxLabel(i)}>
              <header>
                <span className={`lamp${state === 'running' || state === 'adsb' ? ' on' : ''}`} />
                <b>{d.name || i.serial}</b>
                {d.name ? <code>{i.serial}</code> : null}
                <span className={state === 'waiting' || state === 'missing' ? 'warn-text' : 'muted'}>
                  {state ? t(STATE[state] ?? state) : ''}
                  {state === 'running' && st?.started_at ? ` · ${ago(st.started_at)}` : ''}
                  {state === 'running' && st?.params.freq_mhz ? ` · ${fmtNum(Number(st.params.freq_mhz))} MHz` : ''}
                  {st?.role === 'uat' && typeof st.params.aircraft === 'number' ? ` · ${tn('{n} aeronave', '{n} aeronaves', st.params.aircraft)}` : ''}
                  {radio && st?.rds?.ps ? ` · ${st.rds.ps}` : ''}
                </span>
              </header>
              <div className="rx-form">
                <label>
                  {t('Função')}
                  <select value={d.mode} disabled={!canControl} onChange={(e) => edit(i, { mode: e.target.value, freqs: '', gain: '', bias: false })}>
                    {ROLES.map(([id, label]) => {
                      const taken = UNIQUE.includes(id) && items.some((o) => o.serial !== i.serial && draftOf(o).mode === id)
                      return (
                        <option key={id} value={id} disabled={taken}>
                          {t(label)}
                        </option>
                      )
                    })}
                  </select>
                </label>
                <label>
                  {t('Nome ou antena')}
                  <input value={d.name} maxLength={40} disabled={!canControl} onChange={(e) => edit(i, { name: e.target.value })} />
                </label>
                {ONE_FREQ.includes(d.mode) || MANY_FREQS.includes(d.mode) ? (
                  <label className="rx-freqs">
                    {ONE_FREQ.includes(d.mode) ? t('Frequência (MHz)') : t('Canais (MHz, separados por espaço)')}
                    <input
                      value={d.freqs}
                      placeholder={def.freqs}
                      inputMode="decimal"
                      list={SUGGEST[d.mode] ? `rx-${d.mode}` : undefined}
                      disabled={!canControl}
                      onChange={(e) => edit(i, { freqs: e.target.value })}
                    />
                  </label>
                ) : null}
                {!['off', 'main', 'adsb', 'sat'].includes(d.mode) ? (
                  <label className="rx-gain">
                    {t('Ganho (dB)')}
                    <input value={d.gain} placeholder={d.mode === 'uat' ? t('automático') : def.gain} inputMode="decimal" disabled={!canControl} onChange={(e) => edit(i, { gain: e.target.value })} />
                  </label>
                ) : null}
                {d.mode === 'aero' ? (
                  <label className="rx-gain">
                    {t('Taxa (bps)')}
                    <select value={d.rate} disabled={!canControl} onChange={(e) => edit(i, { rate: Number(e.target.value) })}>
                      {[600, 1200, 10500].map((r) => (
                        <option key={r} value={r}>{r}</option>
                      ))}
                    </select>
                  </label>
                ) : null}
                {SATCOM.includes(d.mode) ? (
                  <label className="check" title={t('Põe 4,5 V no cabo da antena. Só ligue com um LNA que peça isso.')}>
                    <input type="checkbox" checked={d.bias} disabled={!canControl} onChange={(e) => edit(i, { bias: e.target.checked })} />
                    {t('Alimentar o LNA pelo cabo (bias tee)')}
                  </label>
                ) : null}
                {radio ? (
                  <button type="button" onClick={() => listen(i.serial)}>
                    <Icon name="volume" /> {t('Ouvir')}
                  </button>
                ) : null}
                {canControl && saved && ['waiting', 'running'].includes(st.state) && !['main', 'adsb'].includes(st.role) ? (
                  <button
                    type="button"
                    onClick={() => api.receiverRestart(i.serial).then(load).catch((e) => flash(String(e)))}
                  >
                    {st.role === 'sat' ? t('Parar captura') : t('Reiniciar')}
                  </button>
                ) : null}
              </div>
              {i.ambiguous ? (
                <p className="hint warn-text">{t('Este serial pode ser confundido com a posição do SDR na lista. Grave um com letras.')}</p>
              ) : null}
              {saved && st.last_error && st.state !== 'running' ? <p className="err">{tApi(st.last_error)}</p> : null}
              {i.log.length ? (
                <details className="dl-log">
                  <summary>{t('Saída do programa')}</summary>
                  <pre>{i.log.join('\n')}</pre>
                </details>
              ) : null}
            </article>
          )
        })}
        {view && !items.length ? <p className="muted">{t('Nenhum RTL-SDR no USB. Confira o cabo e a aba Saúde.')}</p> : null}
      </div>
      {Object.entries(SUGGEST).map(([m, list]) => (
        <datalist key={m} id={`rx-${m}`}>
          {list.map((f) => (
            <option key={f} value={f} />
          ))}
        </datalist>
      ))}

      {error ? <p className="err">{error}</p> : null}
      <div className="row">
        <button className="primary" disabled={!canControl || saving || !items.length || (!dirty && view?.configured)} onClick={save}>
          {t('Salvar receptores')}
        </button>
        {dirty ? (
          <button type="button" onClick={() => setEdits({})}>
            {t('Descartar')}
          </button>
        ) : null}
        {dirty ? <span className="muted">{t('alterado, não salvo')}</span> : null}
        {view?.applying ? <span className="muted">{t('Aplicando. Trocar o SDR do ADS-B leva até um minuto.')}</span> : null}
      </div>
      <p className="hint">{t('Em branco, frequência e ganho usam o padrão mostrado. Vários SDRs pedem um hub USB com fonte própria.')}</p>
    </section>
  )
}
