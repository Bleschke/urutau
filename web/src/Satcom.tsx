// Autor: Brian Leschke — https://github.com/bleschke
import { Fragment, useEffect, useMemo, useState } from 'react'
import { api } from './api'
import type { GoesView, ObsMessage, ObsSource, SatcomMode, SatcomView, StationStatus } from './api'
import { DecoderPanel, ExportLinks } from './decoderKit'
import { ago, clock, fmtBytes, useConfigOnce, useNow, useObs } from './decoderUtil'
import { fmtNum, markApi, t, tApi } from './i18n'
import { NumField } from './NumField'
import { ObjectMap } from './ObjectMap'
import type { MapItem } from './ObjectMap'
import { isOn, runOf } from './receivers'
import { useAuth } from './useAuth'

type RunOpts = { freq?: number; gain?: number; rate?: number; bias?: boolean }
type Props = {
  status: StationStatus | null
  visible: boolean
  busy: boolean
  center: [number, number]
  run: (mode: string, opts: RunOpts) => Promise<void>
  flash: (m: string) => void
  goto: (tab: string) => void
}

const SERVICES: { id: SatcomMode; label: string; title: string; desc: string; presets: { f: number; r?: string }[]; wait: string }[] = [
  {
    id: 'stdc', label: 'Inmarsat-C', title: 'Inmarsat-C',
    desc: markApi('Avisos públicos aos navios: segurança marítima (SafetyNET) e avisos do sistema. As mensagens particulares são descartadas.'),
    presets: [{ f: 1537.7, r: 'AOR-W' }, { f: 1541.45, r: 'AOR-E' }, { f: 1537.1, r: 'IOR' }, { f: 1540.0, r: 'POR' }],
    wait: markApi('Procurando o sinal. O erro do cristal desloca o canal: o programa mede o desvio, tenta por 75 s e passa ao candidato seguinte.'),
  },
  {
    id: 'aero', label: 'Aero', title: 'Inmarsat Aero',
    desc: markApi('ACARS por satélite, do solo para o avião. As mensagens aparecem em Datalink. Cada canal tem a sua taxa.'),
    presets: [{ f: 1545.125, r: 'P-ch' }, { f: 1545.115, r: 'R-ch' }, { f: 1546.092, r: 'C-ch' }],
    wait: markApi('Procurando o sinal. O erro do cristal desloca o canal: o programa mede o desvio, tenta por 75 s e passa ao candidato seguinte.'),
  },
  {
    id: 'orbcomm', label: 'Orbcomm', title: 'Orbcomm',
    desc: markApi('Posição dos satélites Orbcomm em 137–138 MHz, transmitida por eles. O conteúdo dos clientes não é lido.'),
    presets: [], wait: markApi('Só chega sinal quando um satélite passa sobre a estação.'),
  },
  {
    id: 'goes', label: 'GOES', title: 'GOES HRIT',
    desc: markApi('Imagens da Terra e boletins do tempo do GOES. Pede antena parabólica e LNA com filtro em 1,7 GHz.'),
    presets: [{ f: 1694.1, r: 'GOES' }], wait: markApi('Sem quadros ainda. A primeira imagem completa pode levar meia hora depois de o sinal travar.'),
  },
  {
    id: 'gk2a', label: 'GK-2A', title: 'GK-2A (Coreia)',
    desc: markApi('Imagens do satélite coreano GK-2A (LRIT), cobrindo a Ásia-Pacífico. Pede antena parabólica e LNA de banda L.'),
    presets: [{ f: 1692.14, r: 'GK-2A' }], wait: markApi('Sem quadros ainda. Geoestacionário: a antena tem de apontar para o satélite.'),
  },
  {
    id: 'elektro', label: 'Elektro-L', title: 'Elektro-L (Rússia)',
    desc: markApi('Imagens do satélite russo Elektro-L (LRIT), cobrindo Europa e Ásia. Pede antena parabólica e LNA de banda L.'),
    presets: [{ f: 1691.0, r: 'Elektro' }], wait: markApi('Sem quadros ainda. Geoestacionário: a antena tem de apontar para o satélite.'),
  },
  {
    id: 'iridium', label: 'Iridium', title: 'Iridium',
    desc: markApi('Posição dos satélites Iridium e ACARS. Voz, pager e posição de telefones ficam de fora.'),
    presets: [{ f: 1625.4, r: 'ring' }, { f: 1622, r: 'alt' }], wait: markApi('Só rajadas curtas: com antena de banda L e céu aberto, as primeiras posições chegam em minutos.'),
  },
]
const FREQ_KEY = { stdc: 'stdc_freq_mhz', aero: 'aero_freq_mhz', goes: 'goes_freq_mhz', iridium: 'iridium_freq_mhz', gk2a: 'gk2a_freq_mhz', elektro: 'elektro_freq_mhz' } as const
const PRIORITY: Record<string, string> = {
  Distress: markApi('Socorro'), Urgency: markApi('Urgência'), Safety: markApi('Segurança'), Routine: markApi('Rotina'),
}
const str = (v: unknown) => (typeof v === 'string' ? v : '')

export function Satcom({ status, visible, busy, center, run, flash, goto }: Props) {
  const { canControl } = useAuth()
  const [sel, setSel] = useState<SatcomMode>('stdc')
  const [view, setView] = useState<SatcomView | null>(null)
  const [freqs, setFreqs] = useState<Record<string, number>>({ stdc: 1537.7, aero: 1545.125, goes: 1694.1, iridium: 1625.4, gk2a: 1692.14, elektro: 1691.0 })
  const [gain, setGain] = useState(40)
  const [rate, setRate] = useState(1200)
  const [bias, setBias] = useState(false)
  const svc = SERVICES.find((s) => s.id === sel)!
  const running = isOn(status, sel)

  useConfigOnce(status, (c) => {
    setFreqs((f) => ({ ...f, ...Object.fromEntries(Object.entries(FREQ_KEY).flatMap(([m, k]) => (c[k] != null ? [[m, c[k]!]] : []))) }))
    if (c.satcom_gain != null) setGain(c.satcom_gain)
    if (c.aero_rate != null) setRate(c.aero_rate)
    if (c.satcom_bias != null) setBias(c.satcom_bias)
  })

  // com o serviço no ar, o formulário mostra o que está em uso: "Reiniciar" não muda nada sem querer
  const started = running ? runOf(status, sel).started_at : 0
  const params = running ? runOf(status, sel).params : null
  useEffect(() => {
    if (!started || !params) return
    if (sel !== 'orbcomm' && typeof params.freq_mhz === 'number') setFreqs((f) => ({ ...f, [sel]: params.freq_mhz as number }))
    if (typeof params.gain === 'number') setGain(params.gain)
    if (typeof params.rate === 'number') setRate(params.rate)
    setBias(params.bias === true)
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- só ao trocar de serviço ou de execução
  }, [sel, started])

  useEffect(() => {
    if (!visible) return
    const load = () => api.satcom().then(setView).catch(() => {})
    load()
    const id = setInterval(load, 4000)
    return () => clearInterval(id)
  }, [visible])

  const live = view?.live[sel]
  const locked = live?.last_frame ? Date.now() / 1000 - live.last_frame < 120 : false
  const cards = [{ label: t('Sinal'), value: running && live ? (locked ? t('recebendo') : t('procurando')) : '—' }]
  if (running && live?.snr != null) cards.push({ label: 'SNR', value: `${fmtNum(live.snr, 1)} dB` })
  if (sel === 'stdc') cards.push({ label: t('Descartadas'), value: running && live ? String(live.dropped) : '—' })

  return (
    <>
      <div className="row satcom-pick" role="group" aria-label="Satcom">
        {SERVICES.map((s) => (
          <button key={s.id} type="button" className={sel === s.id ? 'on' : ''} aria-pressed={sel === s.id} onClick={() => setSel(s.id)}>
            {s.label}
            {isOn(status, s.id) ? <span className="tab-badge live" title={t('Rodando')} /> : null}
          </button>
        ))}
      </div>

      <DecoderPanel
        title={svc.title}
        desc={t(svc.desc)}
        mode={sel}
        status={status}
        busy={busy || (sel === 'iridium' && view?.iridium_ready === false)}
        stats={{ session: live ? { started: 0, count: live.kept, last_ts: live.last_frame } : null, log: view?.log[sel] ?? [], db_bytes: null }}
        onStart={() => run(sel, { freq: sel === 'orbcomm' ? undefined : freqs[sel], gain, bias, rate: sel === 'aero' ? rate : undefined })}
        onStop={() => run('adsb', {})}
        startLabel={sel === 'orbcomm' ? t('Escutar {f}', { f: '137–138' }) : t('Escutar {f}', { f: fmtNum(freqs[sel], 3) })}
        cards={cards}
        empty={t(svc.wait)}
        logLabel={sel === 'iridium' ? 'iridium-sniffer' : 'satdump'}
        extra={sel === 'stdc' || sel === 'orbcomm' || sel === 'iridium' ? <ExportLinks dataset={sel} /> : null}
      >
        {sel !== 'orbcomm' ? (
          <label>
            {t('Frequência (MHz)')}
            <NumField value={freqs[sel]} digits={3} onChange={(v) => setFreqs((f) => ({ ...f, [sel]: v }))} />
          </label>
        ) : null}
        {sel === 'aero' ? (
          <label>
            {t('Taxa (bps)')}
            <select value={rate} onChange={(e) => setRate(Number(e.target.value))}>
              {[600, 1200, 10500].map((r) => (
                <option key={r} value={r}>{r}</option>
              ))}
            </select>
          </label>
        ) : null}
        <label>
          {t('Ganho (dB)')}
          <NumField value={gain} digits={1} onChange={setGain} />
        </label>
        <label className="check" title={t('Põe 4,5 V no cabo da antena. Só ligue com um LNA que peça isso.')}>
          <input type="checkbox" checked={bias} onChange={(e) => setBias(e.target.checked)} />
          {t('Alimentar o LNA pelo cabo (bias tee)')}
        </label>
        {svc.presets.length > 1 ? (
          <div className="presets">
            {svc.presets.map(({ f, r }) => (
              <button key={f} type="button" className={freqs[sel] === f ? 'on' : ''} onClick={() => setFreqs((x) => ({ ...x, [sel]: f }))} title={r}>
                {fmtNum(f, 3)}{r ? ` · ${r}` : ''}
              </button>
            ))}
          </div>
        ) : null}
      </DecoderPanel>

      {sel === 'iridium' && view?.iridium_ready === false ? (
        <div className="rx-notice">
          <p>{t('O decodificador do Iridium é um programa à parte, compilado no seu computador. Para incluí-lo, ponha no .env e atualize:')}</p>
          <pre>{'echo IRIDIUM=1 >> .env\n./install.sh'}</pre>
        </div>
      ) : null}
      {sel === 'stdc' ? <Notices visible={visible} running={running} /> : null}
      {sel === 'aero' ? (
        <section className="panel">
          <p>
            {t('{n} mensagens nesta sessão.', { n: running ? (live?.kept ?? 0) : 0 })}{' '}
            <button type="button" onClick={() => goto('datalink')}>{t('Ver em Datalink')}</button>
          </p>
        </section>
      ) : null}
      {sel === 'orbcomm' || sel === 'iridium' ? <SatMap key={sel} source={sel} visible={visible} running={running} center={center} /> : null}
      {sel === 'goes' || sel === 'gk2a' || sel === 'elektro' ? <Goes key={sel} service={sel} visible={visible} view={view} canControl={canControl} flash={flash} /> : null}
    </>
  )
}

function Notices({ visible, running }: { visible: boolean; running: boolean }) {
  const [msgs, setMsgs] = useState<ObsMessage[]>([])
  const [q, setQ] = useState('')
  const [open, setOpen] = useState<number | null>(null)
  useEffect(() => {
    if (!visible) return
    const load = () => api.obsMessages('stdc', { q: q || undefined, limit: 100 }).then(setMsgs).catch(() => {})
    const first = setTimeout(load, 250)
    const id = setInterval(load, running ? 5000 : 20_000)
    return () => {
      clearTimeout(first)
      clearInterval(id)
    }
  }, [visible, running, q])
  return (
    <section className="panel dl-messages">
      <div className="panel-head">
        <h2>{t('Avisos')}</h2>
        <p>{t('Um aviso repetido aparece uma vez a cada dois dias. Não use para navegar.')}</p>
      </div>
      <div className="row">
        <input value={q} placeholder={t('buscar no texto')} onChange={(e) => setQ(e.target.value)} />
      </div>
      <div className="table-wrap">
        <table className="dl-table">
          <thead>
            <tr>
              <th>{t('Hora')}</th>
              <th>{t('Prioridade')}</th>
              <th>{t('Serviço')}</th>
              <th>{t('Texto')}</th>
            </tr>
          </thead>
          <tbody>
            {msgs.map((m) => {
              const p = str(m.data.priority)
              const flip = () => setOpen(open === m.id ? null : m.id)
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
                    <td className={p === 'Distress' || p === 'Urgency' ? 'warn-text' : ''}>{PRIORITY[p] ? t(PRIORITY[p]) : p || '—'}</td>
                    <td className="satcom-service">{str(m.data.service)}</td>
                    <td className="dl-text">{m.text}</td>
                  </tr>
                  {open === m.id ? (
                    <tr className="dl-raw">
                      <td colSpan={4}>
                        <pre>{m.text}</pre>
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              )
            })}
            {!msgs.length ? (
              <tr>
                <td colSpan={4} className="muted">{t('Nenhum aviso gravado')}</td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function SatMap({ source, visible, running, center }: { source: ObsSource; visible: boolean; running: boolean; center: [number, number] }) {
  const { objects } = useObs(source, { visible, running, sinceH: 24 })
  const [sel, setSel] = useState<string | null>(null)
  const [track, setTrack] = useState<{ lat: number; lon: number }[]>([])
  const now = useNow()
  const latest = objects.find((o) => o.key === sel)?.last_ts
  useEffect(() => {
    if (!sel) {
      setTrack([])
      return
    }
    // só a passagem atual: a trilha de várias voltas viraria um emaranhado
    api.obsTrack(source, sel, Date.now() / 1000 - 1800).then(setTrack).catch(() => {})
  }, [source, sel, latest])
  const items: MapItem[] = useMemo(
    () =>
      objects.filter((o) => o.lat != null && o.lon != null).map((o) => ({
        key: o.key, lat: o.lat!, lon: o.lon!, label: o.key, color: '#38bdf8', shape: 'diamond' as const, stale: now - o.last_ts > 300,
      })),
    [objects, now],
  )
  return (
    <section className="panel">
      <div className="adsb-layout">
        <div className="map-wrap">
          <ObjectMap center={center} items={items} selected={sel} onSelect={setSel} track={track} visible={visible} zoom={4} />
        </div>
        <div className="adsb-side">
          <div className="table-wrap">
            <table className="ac-table">
              <thead>
                <tr>
                  <th>{t('Satélite')}</th>
                  <th>{t('Altitude (km)')}</th>
                  <th>{t('Visto')}</th>
                </tr>
              </thead>
              <tbody>
                {objects.map((o) => (
                  <tr
                    key={o.key}
                    className={sel === o.key ? 'sel' : ''}
                    tabIndex={0}
                    onClick={() => setSel(o.key)}
                    onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), setSel(o.key))}
                  >
                    <td><code>{o.key}</code></td>
                    <td>{o.alt != null ? fmtNum(o.alt / 1000, 0) : '—'}</td>
                    <td>{ago(o.last_ts)}</td>
                  </tr>
                ))}
                {!objects.length ? (
                  <tr>
                    <td colSpan={3} className="muted">{t('Nenhum satélite nas últimas 24 h')}</td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </section>
  )
}

function Goes({ service, visible, view, canControl, flash }: { service: SatcomMode; visible: boolean; view: SatcomView | null; canControl: boolean; flash: (m: string) => void }) {
  const [g, setG] = useState<GoesView | null>(null)
  const [limits, setLimits] = useState<{ h?: number; gb?: number }>({})
  useEffect(() => {
    if (!visible) return
    const load = () => api.goes(service).then(setG).catch(() => {})
    load()
    const id = setInterval(load, 20_000)
    return () => clearInterval(id)
  }, [visible, service])
  const save = async () => {
    try {
      await api.saveConfig({ goes_keep_h: limits.h ?? view?.goes_keep_h, goes_max_gb: limits.gb ?? view?.goes_max_gb })
      setLimits({})
      flash(t('Limites salvos'))
    } catch (e) {
      flash(tApi(String(e)))
    }
  }
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>{t('Imagens recebidas')}</h2>
        <p>{g ? t('{n} no disco, {b} no total', { n: g.total, b: fmtBytes(g.bytes) }) : '…'}</p>
      </div>
      <div className="row dec-form">
        <label>
          {t('Apagar depois de (horas)')}
          <NumField value={limits.h ?? view?.goes_keep_h ?? 48} digits={0} onChange={(h) => setLimits((l) => ({ ...l, h }))} />
        </label>
        <label>
          {t('Limite no disco (GB)')}
          <NumField value={limits.gb ?? view?.goes_max_gb ?? 5} digits={1} onChange={(gb) => setLimits((l) => ({ ...l, gb }))} />
        </label>
        <button type="button" disabled={!canControl || (limits.h == null && limits.gb == null)} onClick={save}>{t('Salvar')}</button>
      </div>
      {g?.images.length ? (
        <div className="sat-grid">
          {g.images.map((i) => (
            <a key={i.path} href={api.goesFile(i.path, service)} target="_blank" rel="noreferrer">
              <img src={api.goesThumb(i.path, 480, service)} alt={i.name} loading="lazy" />
              <span title={i.name}>{i.group || i.name}</span>
              <span>{clock(i.ts)}</span>
            </a>
          ))}
        </div>
      ) : (
        <p className="muted">{t('Nenhuma imagem ainda')}</p>
      )}
      {g?.bulletins.length ? (
        <details className="dl-log">
          <summary>{t('Boletins (EMWIN)')}</summary>
          <ul className="satcom-bulletins">
            {g.bulletins.map((b) => (
              <li key={b.path}>
                <a href={api.goesFile(b.path, service)} target="_blank" rel="noreferrer">{b.name}</a> <span className="muted">{clock(b.ts)}</span>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  )
}
