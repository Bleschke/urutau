// Autor: Brian Leschke — https://github.com/bleschke
import type { ReceiverStatus, StationStatus } from './api'

/** Receptor reservado para este modo (Meteor e SSTV compartilham o de satélites). */
export function ownRx(status: StationStatus | null | undefined, mode: string): ReceiverStatus | undefined {
  const role = mode === 'sat' || mode === 'sstv' ? 'sat' : mode
  return status?.receivers?.find((r) => r.role === role && r.role !== 'main' && r.role !== 'adsb')
}

/** O modo está rodando em algum receptor, principal ou reservado? */
export function isOn(status: StationStatus | null | undefined, ...modes: string[]): boolean {
  if (modes.includes(status?.mode ?? '')) return true
  return Boolean(status?.receivers?.some((r) => r.role !== 'main' && r.state === 'running' && modes.includes(r.mode)))
}

/** Desde quando roda, e com quais parâmetros. */
export function runOf(status: StationStatus | null | undefined, mode: string) {
  if (status?.mode === mode) return { params: status.params, started_at: status.started_at }
  const r = status?.receivers?.find((x) => x.role !== 'main' && x.mode === mode)
  return { params: r?.params ?? {}, started_at: r?.started_at ?? 0 }
}

export const rxLabel = (r: { name: string; serial: string }) => r.name || r.serial
