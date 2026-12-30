// Autor: Brian Leschke — https://github.com/bleschke
import { useEffect, useState } from 'react'
import { api } from './api'
import type { StationStatus, WefaxView } from './api'
import { DecoderPanel } from './decoderKit'
import { clock, useConfigOnce } from './decoderUtil'
import { Icon } from './Icon'
import { fmtNum, t } from './i18n'
import { NumField } from './NumField'
import { useAuth } from './useAuth'

type Props = {
  status: StationStatus | null
  busy: boolean
  visible: boolean
  flash: (m: string) => void
  run: (mode: string, opts: { gain?: number; freq?: number }) => Promise<void>
}

// Estações de radiofax por região (frequência da portadora em MHz; recepção em USB)
const PRESETS: { f: number; r: string }[] = [
  { f: 4.3179, r: 'NMG US' }, { f: 8.5039, r: 'NMG US' }, { f: 12.7899, r: 'NMG US' },
  { f: 9.9825, r: 'KVM70 HI' }, { f: 16.135, r: 'KVM70 HI' },
  { f: 3.855, r: 'DWD DE' }, { f: 7.880, r: 'DWD DE' }, { f: 13.8825, r: 'DWD DE' },
  { f: 4.610, r: 'GYA UK' }, { f: 11.0865, r: 'GYA UK' },
  { f: 3.6225, r: 'JMH JP' }, { f: 13.9885, r: 'JMH JP' },
]

export function Wefax({ status, busy, visible, flash, run }: Props) {
  const { canControl } = useAuth()
  const [freq, setFreq] = useState(7.88)
  const [gain, setGain] = useState(40)
  const [source, setSource] = useState('rtlsdr')
  const [g, setG] = useState<WefaxView | null>(null)

  useConfigOnce(status, (c) => {
    if (c.wefax_freq_mhz != null) setFreq(c.wefax_freq_mhz)
    if (c.wefax_gain != null) setGain(c.wefax_gain)
    if (c.wefax_source) setSource(c.wefax_source)
  })

  useEffect(() => {
    if (!visible) return
    const load = () => api.wefax().then(setG).catch(() => {})
    load()
    const id = setInterval(load, 15_000)
    return () => clearInterval(id)
  }, [visible])

  const saveSource = async (s: string) => {
    setSource(s)
    try {
      await api.saveConfig({ wefax_source: s })
    } catch (e) {
      flash(String(e))
    }
  }

  return (
    <>
      <DecoderPanel
        title={t('WEFAX · radiofax HF')}
        desc={t('Cartas meteorológicas transmitidas em ondas curtas pelos serviços marítimos. É HF: precisa de um RTL-SDR com amostragem direta, um upconverter ou o áudio de um receptor SSB (ex.: o X6100).')}
        mode="wefax"
        status={status}
        busy={busy}
        stats={{ session: null, log: g ? [] : [], db_bytes: null }}
        onStart={() => run('wefax', { freq, gain })}
        onStop={() => run('adsb', {})}
        startLabel={t('Receber {f}', { f: fmtNum(freq, 3) })}
        cards={[{ label: t('Cartas no disco'), value: g?.total ?? 0 }]}
        empty={t('Sem cartas ainda. As transmissões são em horários fixos; confira o esquema da estação (ex.: NMF, DWD).')}
        logLabel="wefax"
      >
        <label>
          {t('Fonte')}
          <select value={source} disabled={!canControl} onChange={(e) => saveSource(e.target.value)}>
            <option value="rtlsdr">{t('RTL-SDR (amostragem direta)')}</option>
            <option value="audio">{t('Áudio de um receptor SSB')}</option>
          </select>
        </label>
        {source === 'rtlsdr' ? (
          <>
            <label>
              {t('Frequência (MHz)')}
              <NumField value={freq} digits={3} onChange={setFreq} />
            </label>
            <label>
              {t('Ganho (dB)')}
              <NumField value={gain} digits={1} onChange={setGain} />
            </label>
            <div className="presets">
              {PRESETS.map(({ f, r }) => (
                <button key={`${f}-${r}`} type="button" className={freq === f ? 'on' : ''} onClick={() => setFreq(f)} title={r}>
                  {fmtNum(f, 3)} · {r}
                </button>
              ))}
            </div>
          </>
        ) : (
          <p className="hint">{t('Ligue o receptor na estação de radiofax (USB) e conecte o áudio na placa de som. O decodificador lê o áudio do sistema.')}</p>
        )}
      </DecoderPanel>

      <section className="panel">
        <div className="panel-head">
          <h2>{t('Cartas recebidas')}</h2>
        </div>
        {g?.images.length ? (
          <div className="sat-grid">
            {g.images.map((i) => (
              <a key={i.path} href={api.wefaxFile(i.path)} target="_blank" rel="noreferrer">
                <img src={api.wefaxThumb(i.path)} alt={i.name} loading="lazy" />
                <span>{clock(i.ts)}</span>
              </a>
            ))}
          </div>
        ) : (
          <p className="muted">{t('Nenhuma carta ainda')}</p>
        )}
      </section>

      <div className="rx-notice">
        <p><Icon name="alert" /> {t('A ponta de HF (amostragem direta / SSB) não foi testada com sinal real; a decodificação da imagem, sim. Ajuste o ganho e a sintonia fina para a carta sair reta.')}</p>
      </div>
    </>
  )
}
