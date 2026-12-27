// Autor: Brian Leschke — https://github.com/bleschke
import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import type { FeederItem, FeedersView } from './api'
import { Icon } from './Icon'
import { markApi, t, tApi } from './i18n'

const GROUPS: [string, string, string][] = [
  ['adsb', markApi('Aviões (ADS-B)'), markApi('Precisam do ADS-B ligado. Com um só SDR, param de enviar quando ele está em outro modo.')],
  ['sonde', markApi('Radiossondas'), markApi('Envia as sondas e a posição da estação enquanto a busca está rodando.')],
  ['ais', markApi('Navios (AIS)'), markApi('Envia enquanto o AIS está rodando. Cada rede dá a você um endereço e uma porta UDP.')],
  ['aprs', markApi('Gateway APRS'), markApi('Repassa à rede mundial os pacotes que o APRS recebe. Só recepção: exige indicativo de radioamador.')],
  ['datalink', 'ACARS / VDL2', markApi('Envia enquanto o ACARS ou o VDL2 está rodando.')],
]
const STATE: Record<string, string> = {
  running: markApi('rodando'),
  restarting: markApi('reiniciando'),
  stopped: markApi('parado'),
  pulling: markApi('baixando a imagem'),
  error: markApi('erro'),
  connecting: markApi('conectando'),
  connected: markApi('conectado'),
}

type Row = { on: boolean } & Record<string, string | boolean>
type Station = { name: string; alt: string; mlat: boolean }
type Props = { visible: boolean; canControl: boolean; flash: (m: string) => void; goto: (tab: string) => void }

export function Feeders({ visible, canControl, flash, goto }: Props) {
  const [view, setView] = useState<FeedersView | null>(null)
  const [edits, setEdits] = useState<Record<string, Row>>({})
  const [station, setStation] = useState<Station | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const dirty = Object.keys(edits).length > 0 || station !== null

  const load = useCallback(() => api.feeders().then(setView).catch(() => {}), [])
  useEffect(() => {
    if (!visible) return
    load()
    const id = setInterval(load, 5000)
    return () => clearInterval(id)
  }, [visible, load])

  const rowOf = (f: FeederItem): Row => edits[f.id] ?? { ...f.values, on: f.on }
  const edit = (f: FeederItem, patch: Partial<Row>) => {
    setError('')
    setEdits((e) => ({ ...e, [f.id]: { ...rowOf(f), ...patch } as Row }))
  }
  const st: Station = station ?? {
    name: view?.station.name ?? '',
    alt: view?.station.alt_m != null ? String(view.station.alt_m) : '',
    mlat: Boolean(view?.station.mlat),
  }
  const editSt = (p: Partial<Station>) => {
    setError('')
    setStation({ ...st, ...p })
  }

  const save = async () => {
    setSaving(true)
    setError('')
    try {
      const alt = st.alt.trim() === '' ? null : Number(st.alt.replace(',', '.'))
      const r = await api.feedersSave({ station: { name: st.name, alt_m: alt, mlat: st.mlat }, items: edits })
      if (!r.ok) {
        setError(tApi(r.error ?? ''))
        return
      }
      setView(r)
      setEdits({})
      setStation(null)
      flash(t('Feeders salvos'))
    } catch (e) {
      setError(String(e))
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <section className="panel">
        <div className="panel-head">
          <h2>{t('Feeders')}</h2>
          <p>{t('Compartilhe o que a estação recebe. Tudo começa desligado.')}</p>
        </div>
        <div className="rx-form">
          <label>
            {t('Nome da estação nas redes')}
            <input value={st.name} maxLength={32} disabled={!canControl} onChange={(e) => editSt({ name: e.target.value })} />
          </label>
          <label>
            {t('Altitude da antena (m)')}
            <input value={st.alt} inputMode="decimal" disabled={!canControl} onChange={(e) => editSt({ alt: e.target.value })} />
          </label>
        </div>
        <label className="check rx-check">
          <input type="checkbox" checked={st.mlat} disabled={!canControl} onChange={(e) => editSt({ mlat: e.target.checked })} />
          {t('Participar do MLAT nas redes ligadas (envia a posição exata da antena)')}
        </label>
        {view && !view.has_location ? (
          <p className="hint">
            {t('Algumas redes pedem a localização da estação.')}{' '}
            <button type="button" className="linklike" onClick={() => goto('config')}>
              {t('Definir localização')}
            </button>
          </p>
        ) : null}
      </section>

      {GROUPS.map(([g, title, desc]) => (
        <section className="panel" key={g}>
          <div className="panel-head">
            <h2>{t(title)}</h2>
            <p>{t(desc)}</p>
          </div>
          <div className="rx-list">
            {(view?.feeders ?? [])
              .filter((f) => f.group === g)
              .map((f) => {
                const row = rowOf(f)
                return (
                  <article key={f.id} className="rx" aria-label={f.name}>
                    <header>
                      <label className="check">
                        <input type="checkbox" checked={row.on} disabled={!canControl} onChange={(e) => edit(f, { on: e.target.checked })} />
                        <b>{f.name}</b>
                      </label>
                      {f.on && f.status.state ? (
                        <span className={['error', 'restarting', 'stopped'].includes(f.status.state) ? 'warn-text' : 'muted'}>
                          {t(STATE[f.status.state] ?? f.status.state)}
                          {f.kind === 'service' ? ` · ${t('{n} enviados, {m} retidos', { n: f.status.sent ?? 0, m: f.status.skipped ?? 0 })}` : ''}
                        </span>
                      ) : null}
                      {f.url ? (
                        <a href={f.url} target="_blank" rel="noreferrer">
                          {t('site')} <Icon name="external" size={12} />
                        </a>
                      ) : null}
                    </header>
                    {row.on && f.fields.length ? (
                      <div className="rx-form">
                        {f.fields.map((x) => (
                          <label key={x.name} className={x.name === 'dest' ? 'rx-freqs' : ''}>
                            {tApi(x.label)}
                            <input
                              value={String(row[x.name] ?? '')}
                              spellCheck={false}
                              autoComplete="off"
                              required={x.required}
                              disabled={!canControl}
                              onChange={(e) => edit(f, { [x.name]: e.target.value })}
                            />
                          </label>
                        ))}
                      </div>
                    ) : null}
                    {row.on && f.signup ? (
                      <details className="dl-log">
                        <summary>{t('Ainda não tenho uma chave')}</summary>
                        <p>{t('Rode no computador da estação e informe o e-mail da sua conta. Responda: MLAT "no", tipo de receptor 4, conexão 1, host 127.0.0.1, porta 30005 e "no" nas duas últimas. No fim ele mostra a chave.')}</p>
                        <pre>{f.signup}</pre>
                      </details>
                    ) : null}
                    {f.on && f.status.detail ? <p className="hint rx-line">{f.status.detail}</p> : null}
                    {canControl && f.on && f.kind === 'container' ? (
                      <button type="button" className="linklike" onClick={() => api.feederRestart(f.id).then(load).catch((e) => flash(String(e)))}>
                        {t('Reiniciar')}
                      </button>
                    ) : null}
                  </article>
                )
              })}
          </div>
        </section>
      ))}

      <section className="panel rx-save">
        {error ? <p className="err">{error}</p> : null}
        <div className="row">
          <button className="primary" disabled={!canControl || saving || !dirty} onClick={save}>
            {t('Salvar feeders')}
          </button>
          {dirty ? <span className="muted">{t('alterado, não salvo')}</span> : null}
        </div>
      </section>
    </>
  )
}
